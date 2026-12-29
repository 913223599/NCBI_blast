# -*- coding: utf-8 -*-
"""平台级统一 AI 网关薄路由（/api/ai-gateway/*）。"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from src.backend.services.ai_gateway_service import get_ai_gateway_service
from src.core.ai_gateway import (
    TERMINAL_STATUSES,
    AgentCreate,
    AgentSpec,
    Claim,
    Completion,
    Failure,
    GatewayConflictError,
    GatewayNotFoundError,
    Invocation,
    Lease,
    ResumeSpec,
    RetrySpec,
    RunSpec,
    StepSpec,
    TaskCreate,
)

router = APIRouter(prefix="/api/ai-gateway", tags=["ai_gateway"])


class HttpProviderCreateRequest(BaseModel):
    name: str = Field(min_length=6, max_length=75, pattern=r"^http_[a-z0-9_-]{1,70}$")
    base_url: str = Field(min_length=8, max_length=500)
    api_key_env: Optional[str] = None
    model: str = Field(default="", max_length=200)


def _extract_token(authorization: Optional[str], x_gateway_token: Optional[str]) -> str:
    if x_gateway_token:
        return x_gateway_token.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def _require_bridge_auth(authorization: Optional[str], x_gateway_token: Optional[str]) -> None:
    svc = get_ai_gateway_service()
    token = _extract_token(authorization, x_gateway_token)
    if not svc.verify_token(token):
        raise HTTPException(status_code=401, detail="网关配对令牌无效或缺失")


def _handle_domain_error(exc: Exception) -> HTTPException:
    if isinstance(exc, GatewayNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, GatewayConflictError):
        return HTTPException(status_code=409, detail=exc.detail)
    return HTTPException(status_code=422, detail=str(exc))


@router.get("/health")
async def gateway_health() -> Dict[str, Any]:
    svc = get_ai_gateway_service()
    return {
        "status": "degraded" if svc.scheduler.scheduler_error else "ok",
        "scheduler_error": svc.scheduler.scheduler_error,
    }


@router.get("/providers")
async def list_providers() -> List[Dict[str, Any]]:
    return get_ai_gateway_service().providers.describe()


@router.post("/providers/http", status_code=201)
async def register_http_provider(req: HttpProviderCreateRequest) -> Dict[str, Any]:
    try:
        return get_ai_gateway_service().register_http_provider(
            name=req.name,
            base_url=req.base_url,
            api_key_env=req.api_key_env,
            model=req.model,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/tasks", status_code=201)
async def create_task(spec: TaskCreate) -> Dict[str, Any]:
    svc = get_ai_gateway_service()
    if not svc.providers.is_known(spec.provider):
        raise HTTPException(status_code=422, detail="provider 未配置；自定义工作进程请用 worker_* 标识")
    try:
        created = svc.store.create(spec)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    svc.scheduler.notify()
    return created


@router.get("/tasks")
async def list_tasks(limit: int = Query(default=100, ge=1, le=1000)) -> List[Dict[str, Any]]:
    svc = get_ai_gateway_service()
    svc.store.expire()
    return svc.store.list(limit)


@router.get("/tasks/{task_id}")
async def get_task(task_id: str) -> Dict[str, Any]:
    task = get_ai_gateway_service().store.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


@router.get("/tasks/{task_id}/wait")
async def wait_task(task_id: str, timeout: float = Query(default=30, ge=0, le=60)) -> Dict[str, Any]:
    svc = get_ai_gateway_service()
    deadline = time.monotonic() + timeout
    while True:
        svc.store.expire()
        task = svc.store.get(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        if task["status"] in TERMINAL_STATUSES or time.monotonic() >= deadline:
            return task
        await asyncio.sleep(min(0.2, max(0.0, deadline - time.monotonic())))


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str) -> Dict[str, Any]:
    svc = get_ai_gateway_service()
    task = svc.store.cancel(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    svc.scheduler.notify()
    return task


@router.post("/tasks/{task_id}/retry", status_code=201)
async def retry_task(task_id: str, spec: RetrySpec) -> Dict[str, Any]:
    svc = get_ai_gateway_service()
    prev = svc.store.get(task_id)
    if prev is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if prev["status"] not in ("failed", "cancelled"):
        raise HTTPException(status_code=409, detail="仅失败或已取消的任务允许重试")
    try:
        retried = svc.store.create(
            TaskCreate(
                provider=prev["provider"],
                prompt=prev["prompt"],
                model=prev["model"],
                timeout_seconds=spec.timeout_seconds,
                idempotency_key=spec.idempotency_key,
            ),
            retry_of=task_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    svc.scheduler.notify()
    return retried


@router.post("/bridge/token")
async def get_bridge_token() -> Dict[str, str]:
    """返回本机配对令牌供前端向浏览器扩展或桌面端 Worker 配对。"""
    return {"token": get_ai_gateway_service().token}


@router.post("/bridge/claim")
async def bridge_claim(
    req: Claim,
    authorization: Optional[str] = Header(default=None),
    x_gateway_token: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    _require_bridge_auth(authorization, x_gateway_token)
    svc = get_ai_gateway_service()
    if req.provider in svc.providers.local_names:
        raise HTTPException(status_code=422, detail="本地执行通道不支持外部 Worker 租约领取")
    svc.orchestrator.tick()
    task = svc.store.claim(req.provider, req.worker_id)
    return {"task": task}


@router.post("/bridge/tasks/{task_id}/heartbeat")
async def bridge_heartbeat(
    task_id: str,
    req: Lease,
    authorization: Optional[str] = Header(default=None),
    x_gateway_token: Optional[str] = Header(default=None),
) -> Dict[str, bool]:
    _require_bridge_auth(authorization, x_gateway_token)
    ok = get_ai_gateway_service().store.finish_lease(task_id, req.worker_id, req.claim_token, "heartbeat")
    if not ok:
        raise HTTPException(status_code=409, detail="任务租约已过期或已被撤销")
    return {"ok": True}


@router.post("/bridge/tasks/{task_id}/complete")
async def bridge_complete(
    task_id: str,
    req: Completion,
    authorization: Optional[str] = Header(default=None),
    x_gateway_token: Optional[str] = Header(default=None),
) -> Dict[str, bool]:
    _require_bridge_auth(authorization, x_gateway_token)
    svc = get_ai_gateway_service()
    ok = svc.store.finish_lease(task_id, req.worker_id, req.claim_token, "complete", req.result)
    if not ok:
        raise HTTPException(status_code=409, detail="任务租约已失效或内容冲突")
    svc.scheduler.notify()
    return {"ok": True}


@router.post("/bridge/tasks/{task_id}/fail")
async def bridge_fail(
    task_id: str,
    req: Failure,
    authorization: Optional[str] = Header(default=None),
    x_gateway_token: Optional[str] = Header(default=None),
) -> Dict[str, bool]:
    _require_bridge_auth(authorization, x_gateway_token)
    svc = get_ai_gateway_service()
    ok = svc.store.finish_lease(task_id, req.worker_id, req.claim_token, "fail", req.error)
    if not ok:
        raise HTTPException(status_code=409, detail="任务租约已失效或内容冲突")
    svc.scheduler.notify()
    return {"ok": True}


@router.post("/agents", status_code=201)
async def create_agent(spec: AgentCreate) -> Dict[str, Any]:
    try:
        return get_ai_gateway_service().orchestrator.save_agent(spec.id, spec, create=True)
    except Exception as exc:
        raise _handle_domain_error(exc) from exc


@router.put("/agents/{agent_id}")
async def update_agent(agent_id: str, spec: AgentSpec) -> Dict[str, Any]:
    try:
        return get_ai_gateway_service().orchestrator.save_agent(agent_id, spec)
    except Exception as exc:
        raise _handle_domain_error(exc) from exc


@router.get("/agents")
async def list_agents() -> List[Dict[str, Any]]:
    return get_ai_gateway_service().orchestrator.list_agents()


@router.get("/agents/{agent_id}")
async def get_agent(agent_id: str) -> Dict[str, Any]:
    try:
        return get_ai_gateway_service().orchestrator.get_agent(agent_id)
    except Exception as exc:
        raise _handle_domain_error(exc) from exc


@router.post("/agents/{agent_id}/invoke", status_code=201)
async def invoke_agent(agent_id: str, req: Invocation) -> Dict[str, Any]:
    svc = get_ai_gateway_service()
    try:
        run = svc.orchestrator.create_run(
            RunSpec(
                objective=req.task,
                context=req.context,
                timeout_seconds=req.timeout_seconds,
                idempotency_key=req.idempotency_key,
                steps=[StepSpec(id="answer", agent_id=agent_id, task=req.task)],
                final_step="answer",
            )
        )
    except Exception as exc:
        raise _handle_domain_error(exc) from exc
    svc.scheduler.notify()
    return run


@router.post("/runs", status_code=201)
async def create_run(spec: RunSpec) -> Dict[str, Any]:
    svc = get_ai_gateway_service()
    try:
        run = svc.orchestrator.create_run(spec)
    except Exception as exc:
        raise _handle_domain_error(exc) from exc
    svc.scheduler.notify()
    return run


@router.get("/runs")
async def list_runs(limit: int = Query(default=100, ge=1, le=1000)) -> List[Dict[str, Any]]:
    return get_ai_gateway_service().orchestrator.list_runs(limit)


@router.get("/runs/{run_id}")
async def get_run(run_id: str) -> Dict[str, Any]:
    try:
        return get_ai_gateway_service().orchestrator.get_run(run_id)
    except Exception as exc:
        raise _handle_domain_error(exc) from exc


@router.get("/runs/{run_id}/wait")
async def wait_run(run_id: str, timeout: float = Query(default=30, ge=0, le=60)) -> Dict[str, Any]:
    svc = get_ai_gateway_service()
    deadline = time.monotonic() + timeout
    while True:
        try:
            run = svc.orchestrator.get_run(run_id)
        except Exception as exc:
            raise _handle_domain_error(exc) from exc
        if run["status"] in TERMINAL_STATUSES or time.monotonic() >= deadline:
            return run
        await asyncio.sleep(min(0.2, max(0.0, deadline - time.monotonic())))


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: str) -> Dict[str, Any]:
    svc = get_ai_gateway_service()
    try:
        run = svc.orchestrator.cancel(run_id)
    except Exception as exc:
        raise _handle_domain_error(exc) from exc
    svc.scheduler.notify()
    return run


@router.post("/runs/{run_id}/resume")
async def resume_run(run_id: str, spec: ResumeSpec) -> Dict[str, Any]:
    svc = get_ai_gateway_service()
    try:
        run = svc.orchestrator.resume(run_id, spec)
    except Exception as exc:
        raise _handle_domain_error(exc) from exc
    svc.scheduler.notify()
    return run


@router.get("/extension.zip")
async def download_gateway_extension_zip(request: Request) -> Response:
    port = request.url.port or 8765
    data = get_ai_gateway_service().build_extension_zip(api_port=port)
    encoded = quote("biostation-ai-gateway-extension.zip")
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded}",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
