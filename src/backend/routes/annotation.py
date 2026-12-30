# -*- coding: utf-8 -*-
"""
功能注释 API 路由 (FastAPI)
"""
import logging
from typing import Dict, Any
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from src.analysis.annotation.types import AnnotationRunRequest, FastaInspectRequest
from src.analysis.annotation.manager import get_annotation_manager

logger = logging.getLogger("api.analysis.annotation")
router = APIRouter(prefix="/analysis/annotation", tags=["Annotation"])


@router.post("/inspect")
async def inspect_fasta(req: FastaInspectRequest):
    """
    快速预检查并解析 FASTA 序列的 Contig 列表与长度统计
    """
    if not req.fasta_path and not (req.fasta_content and req.fasta_content.strip()):
        raise HTTPException(status_code=400, detail="必须提供 fasta_path 或 fasta_content")

    manager = get_annotation_manager()
    result = manager.inspect_fasta(fasta_path=req.fasta_path, fasta_content=req.fasta_content)
    return result


@router.post("/run")
async def run_annotation(req: AnnotationRunRequest):
    """
    提交并启动 FASTA 功能注释任务
    支持通过 fasta_path 本地路径或 fasta_content 字符串内容提交
    """
    if not req.fasta_path and not (req.fasta_content and req.fasta_content.strip()):
        raise HTTPException(status_code=400, detail="必须提供 fasta_path 或 fasta_content")
        
    manager = get_annotation_manager()
    result = await manager.submit_task(req)
    return result


@router.get("/queue/status")
async def get_annotation_queue_status():
    """获取当前功能注释排队与计算引擎状态快照"""
    manager = get_annotation_manager()
    status = await manager.get_queue_status()
    return {"success": True, "data": status}


@router.post("/queue/reorder")
async def reorder_annotation_queue(req: Dict[str, Any]):
    """对等待中的注释任务重排优先级"""
    task_ids = req.get("task_ids", [])
    manager = get_annotation_manager()
    manager.reorder_queue(task_ids)
    return {"success": True, "message": "队列排队顺序已更新"}


@router.post("/queue/pause")
async def pause_annotation_queue():
    """挂起功能注释等待队列新任务派发"""
    manager = get_annotation_manager()
    status = manager.pause_queue()
    return {"success": True, "data": status}


@router.post("/queue/resume")
async def resume_annotation_queue():
    """恢复功能注释等待队列新任务派发"""
    manager = get_annotation_manager()
    status = manager.resume_queue()
    return {"success": True, "data": status}


@router.get("/history")
async def get_annotation_history(limit: int = 200):
    """获取所有注释历史任务列表"""
    manager = get_annotation_manager()
    tasks = manager.list_history(limit=limit)
    return {"success": True, "data": tasks}


@router.get("/{task_id}/result")
async def get_annotation_result(task_id: str):
    """获取指定任务的详细分析结果与特征数据"""
    manager = get_annotation_manager()
    result = manager.get_task_result(task_id)
    if not result:
        raise HTTPException(status_code=404, detail=f"未找到任务 {task_id}")
    return {"success": True, "data": result}


@router.get("/{task_id}/download/{file_type}")
async def download_annotation_file(task_id: str, file_type: str):
    """下载指定格式的产物文件 (gbk, gff, faa, ffn, tsv, json)"""
    manager = get_annotation_manager()
    file_path = manager.get_task_file_path(task_id, file_type)
    if not file_path or not file_path.exists():
        raise HTTPException(status_code=404, detail=f"未找到任务 {task_id} 的 {file_type} 产物文件")
        
    media_types = {
        "gbk": "text/plain",
        "gff": "text/plain",
        "faa": "text/plain",
        "ffn": "text/plain",
        "tsv": "text/tab-separated-values",
        "json": "application/json"
    }
    media_type = media_types.get(file_type.lower(), "application/octet-stream")
    return FileResponse(
        path=str(file_path),
        filename=file_path.name,
        media_type=media_type
    )


@router.post("/{task_id}/cancel")
async def cancel_annotation_task(task_id: str):
    """取消排队中或正在运行的注释任务，并立即终止底层计算进程"""
    manager = get_annotation_manager()
    success = await manager.cancel_task_async(task_id)
    return {
        "success": success,
        "status": "cancelled" if success else "not_found",
        "message": "任务已终止并取消" if success else "任务未在运行或不存在",
    }


@router.delete("/{task_id}")
async def delete_annotation_task(task_id: str):
    """删除注释任务及其物理文件"""
    manager = get_annotation_manager()
    success = manager.delete_task(task_id)
    return {"success": success, "message": "任务已彻底删除" if success else "删除失败"}


@router.post("/{task_id}/open-folder")
async def open_annotation_folder(task_id: str):
    """在系统资源管理器中打开并高亮定位注释结果目录"""
    import subprocess
    import sys

    clean_id = (task_id or "").strip()
    if not clean_id or any(sep in clean_id for sep in ("/", "\\", "..")):
        raise HTTPException(status_code=400, detail=f"非法的任务 ID: {task_id}")

    manager = get_annotation_manager()
    results_root = manager.results_dir.resolve()
    task_dir = (results_root / clean_id).resolve()
    if not task_dir.is_relative_to(results_root):
        raise HTTPException(status_code=400, detail=f"非法的任务目录路径: {task_id}")
    if not task_dir.exists():
        raise HTTPException(status_code=404, detail=f"注释结果目录不存在: {clean_id}")

    try:
        gbk_file = task_dir / f"{clean_id}.gbk"
        if not gbk_file.exists():
            gbk_candidates = list(task_dir.glob("*.gbk"))
            if gbk_candidates:
                gbk_file = gbk_candidates[0]

        if sys.platform == "win32":
            if gbk_file.exists():
                subprocess.Popen(["explorer.exe", f"/select,{gbk_file.resolve()}"])
            else:
                subprocess.Popen(["explorer.exe", str(task_dir)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(task_dir)])
        else:
            subprocess.Popen(["xdg-open", str(task_dir)])
        return {"success": True, "message": "已在系统资源管理器中定位产物", "path": str(task_dir)}
    except Exception as e:
        logger.warning(f"打开资源管理器失败: {e}")
        return {"success": False, "error": str(e)}
