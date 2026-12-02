# -*- coding: utf-8 -*-
"""
存储空间管理维护薄路由。
严格遵守单向分层约束，业务逻辑由 src/backend/services/storage_maintenance.py 承担。
"""
from __future__ import annotations

import logging
from typing import List

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from ...core.broadcaster import broadcaster
from ..services.storage_maintenance import get_storage_maintenance_service

logger = logging.getLogger("api_server.storage")
router = APIRouter(tags=["Storage Maintenance"])


class StorageDeleteRequest(BaseModel):
    paths: List[str] = Field(default_factory=list)


class StorageOpenDirRequest(BaseModel):
    rel_path: str = ""


@router.get("/api/settings/storage/overview")
async def get_storage_overview():
    """扫描工作站磁盘占用并按分类与分组返回摘要统计。"""
    service = get_storage_maintenance_service()
    return await run_in_threadpool(service.get_overview)


@router.get("/api/settings/storage/category/{category_id}/items")
async def get_storage_category_items(
    category_id: str,
    sort_by: str = "size",
    order: str = "desc",
    min_age_days: int = 0,
    min_size_mb: float = 0.0,
    query: str = "",
):
    """按分类下钻查询可管理条目列表，支持排序与多维筛选。"""
    service = get_storage_maintenance_service()
    try:
        return await run_in_threadpool(
            service.list_category_items,
            category_id,
            sort_by=sort_by,
            order=order,
            min_age_days=max(0, int(min_age_days)),
            min_size_mb=max(0.0, float(min_size_mb)),
            query=query,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


async def _broadcast_storage_sync_updates(result: dict) -> None:
    await broadcaster.broadcast("data_updated", {"module": "storage"})
    db_sync = result.get("db_sync") or {}
    for mod in db_sync.get("synced_modules") or []:
        await broadcaster.broadcast("data_updated", {"module": mod})
    if int(db_sync.get("links_cleaned") or 0) > 0:
        await broadcaster.broadcast("data_updated", {"module": "strain"})


@router.post("/api/settings/storage/delete")
async def delete_storage_items(req: StorageDeleteRequest):
    """安全删除选中的结果文件或目录，释放磁盘空间并同步关联数据库。"""
    service = get_storage_maintenance_service()
    result = await run_in_threadpool(service.delete_items, req.paths)
    if result.get("deleted_count", 0) > 0:
        await _broadcast_storage_sync_updates(result)
    return result


@router.post("/api/settings/storage/clean_cache")
async def clean_storage_cache():
    """一键清理所有安全可清理缓存与临时文件目录。"""
    service = get_storage_maintenance_service()
    result = await run_in_threadpool(service.clean_safe_cache)
    if result.get("deleted_count", 0) > 0:
        await _broadcast_storage_sync_updates(result)
    return result


@router.post("/api/settings/storage/open_dir")
async def open_storage_directory(req: StorageOpenDirRequest):
    """在系统文件管理器中打开指定工作区相对路径。"""
    service = get_storage_maintenance_service()
    try:
        return await run_in_threadpool(service.open_directory, req.rel_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
