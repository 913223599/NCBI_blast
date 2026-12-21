# -*- coding: utf-8 -*-
"""
统一本地数据库导出备份与恢复薄路由 (/api/db-backup/*)。

所有涉及宿主机本地磁盘读写的端点均强制校验本机回环访问，阻止局域网远端操作。
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import List, Literal, Optional

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from ..services.db_backup import get_db_backup_manager
from ..services.local_desktop_service import ensure_loopback_request, open_local_folder_safe

logger = logging.getLogger("api_server.db_backup")
router = APIRouter(prefix="/api/db-backup", tags=["Database Backup & Restore"])


class DbExportRequest(BaseModel):
    db_ids: List[str] = Field(default_factory=list)
    destination_dir: Optional[str] = None
    package_mode: Literal["directory", "zip"] = "directory"
    include_companion_assets: bool = True
    note: str = ""


class DbInspectRequest(BaseModel):
    source_path: str = ""


class DbRestoreRequest(BaseModel):
    source_path: str = ""
    db_ids: List[str] = Field(default_factory=list)
    include_companion_assets: bool = True
    rewrite_abs_paths: bool = True


class DbOpenDirRequest(BaseModel):
    target_path: str = ""


class DbDeleteBackupRequest(BaseModel):
    backup_path: str = ""


@router.get("/catalog")
async def get_backup_catalog(refresh: bool = False):
    """获取当前工作站全部可备份数据库清单、默认目录及活跃任务。"""
    mgr = get_db_backup_manager()
    return await run_in_threadpool(lambda: mgr.get_catalog(force_refresh=refresh))


@router.get("/backups")
async def list_local_backups():
    """列出默认本地备份目录下的历史备份包与恢复前自动留底快照。"""
    mgr = get_db_backup_manager()
    items = await run_in_threadpool(mgr.list_local_backups)
    return {"success": True, "items": items}


@router.post("/export")
async def start_export_job(req: DbExportRequest, request: Request):
    """启动单库或多库导出备份任务。"""
    ensure_loopback_request(request, action_label="导出本地数据库备份")
    mgr = get_db_backup_manager()
    try:
        return await run_in_threadpool(
            lambda: mgr.start_export(
                db_ids=req.db_ids,
                destination_dir=req.destination_dir,
                package_mode=req.package_mode,
                include_companion_assets=req.include_companion_assets,
                note=req.note,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/inspect")
async def inspect_backup(req: DbInspectRequest, request: Request):
    """校验并预览指定备份文件夹或压缩包内容。"""
    ensure_loopback_request(request, action_label="读取本地备份文件")
    mgr = get_db_backup_manager()
    try:
        return await run_in_threadpool(mgr.inspect_backup, req.source_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/upload-archive")
async def upload_backup_archive(request: Request, file: UploadFile = File(...)):
    """流式上传 .biobak.zip 备份包并自动返回校验预览结果。"""
    ensure_loopback_request(request, action_label="上传数据库备份包")
    mgr = get_db_backup_manager()
    try:
        return await run_in_threadpool(
            lambda: mgr.save_uploaded_archive(file.filename or "backup.biobak.zip", file.file)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    finally:
        await file.close()


@router.post("/restore")
async def start_restore_job(req: DbRestoreRequest, request: Request):
    """校验后启动单库或多库恢复任务（恢复前自动留底）。"""
    ensure_loopback_request(request, action_label="恢复本地数据库")
    mgr = get_db_backup_manager()
    try:
        return await run_in_threadpool(
            lambda: mgr.start_restore(
                source_path=req.source_path,
                db_ids=req.db_ids,
                include_companion_assets=req.include_companion_assets,
                rewrite_abs_paths=req.rewrite_abs_paths,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/jobs")
async def list_backup_jobs():
    mgr = get_db_backup_manager()
    return {"success": True, "items": mgr.list_jobs()}


@router.get("/jobs/{job_id}")
async def get_backup_job(job_id: str):
    mgr = get_db_backup_manager()
    job = mgr.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"success": True, "job": job}


@router.post("/jobs/{job_id}/cancel")
async def cancel_backup_job(job_id: str, request: Request):
    ensure_loopback_request(request, action_label="取消数据库备份或恢复任务")
    mgr = get_db_backup_manager()
    return mgr.cancel_job(job_id)


@router.get("/jobs/{job_id}/download")
async def download_backup_archive(job_id: str, request: Request):
    ensure_loopback_request(request, action_label="下载数据库备份包")
    mgr = get_db_backup_manager()
    job = mgr.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if job.get("status") != "success" or job.get("package_mode") != "zip":
        raise HTTPException(status_code=400, detail="该任务没有可下载的压缩包产物")
    output_path = Path(str(job.get("output_path") or ""))
    if not output_path.is_file():
        raise HTTPException(status_code=404, detail="备份压缩包文件已不存在")
    return FileResponse(
        path=str(output_path),
        media_type="application/zip",
        filename=output_path.name,
    )


@router.post("/open-dir")
async def open_backup_directory(req: DbOpenDirRequest, request: Request):
    ensure_loopback_request(request, action_label="打开本地备份目录")
    raw_target = (req.target_path or "").strip()
    if not raw_target:
        raise HTTPException(status_code=400, detail="请提供有效的目录或文件路径")
    target = Path(raw_target).expanduser()
    try:
        if target.is_file():
            open_local_folder_safe(target.parent, select_file=target)
        else:
            open_local_folder_safe(target)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        logger.warning("打开备份目录失败 (%s): %s", target, exc)
        raise HTTPException(status_code=500, detail=f"打开目录失败: {exc}") from exc
    return {"success": True}


@router.post("/backups/delete")
async def delete_local_backup(req: DbDeleteBackupRequest, request: Request):
    ensure_loopback_request(request, action_label="删除本地备份快照")
    mgr = get_db_backup_manager()
    try:
        return await run_in_threadpool(mgr.delete_local_backup, req.backup_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
