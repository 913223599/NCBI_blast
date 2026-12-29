# -*- coding: utf-8 -*-
"""
基因组共线性比较分析路由 (FastAPI 薄路由层)
"""
from __future__ import annotations

import logging
from fastapi import APIRouter, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse

from src.analysis.synteny.manager import get_synteny_manager
from src.analysis.synteny.types import (
    SyntenyExtractRegionRequest,
    SyntenyRenameRequest,
    SyntenyRunRequest,
)

logger = logging.getLogger("api.analysis.synteny")
router = APIRouter(prefix="/analysis/synteny", tags=["Synteny"])


@router.get("/sources")
async def get_synteny_sources():
    """聚合可用于共线性分析的拼接任务、注释任务、菌毒种库已测序样本及工具就绪度。"""
    manager = get_synteny_manager()
    data = await run_in_threadpool(manager.list_sources)
    return {"success": True, "data": data}


@router.get("/history")
async def get_synteny_history(limit: int = Query(default=200, ge=1, le=500)):
    """获取共线性比较分析历史任务列表。"""
    manager = get_synteny_manager()
    return {"success": True, "data": manager.list_history(limit=limit)}


@router.get("/queue/status")
async def get_synteny_queue_status():
    """获取共线性分析任务队列快照。"""
    manager = get_synteny_manager()
    return {"success": True, "data": manager.get_queue_status()}


@router.post("/queue/pause")
async def pause_synteny_queue():
    """挂起共线性等待队列新任务派发。"""
    manager = get_synteny_manager()
    manager.queue.pause()
    return {"success": True, "data": manager.get_queue_status()}


@router.post("/queue/resume")
async def resume_synteny_queue():
    """恢复共线性等待队列任务派发。"""
    manager = get_synteny_manager()
    manager.queue.resume()
    return {"success": True, "data": manager.get_queue_status()}


@router.post("/submit")
async def submit_synteny(req: SyntenyRunRequest):
    """异步提交共线性分析任务至调度队列。"""
    if len(req.genomes) < 2:
        raise HTTPException(status_code=400, detail="共线性分析至少需要选择 2 条基因组")
    manager = get_synteny_manager()
    try:
        return await manager.submit_task(req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("共线性分析入队失败: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"共线性分析入队失败: {exc}") from exc


@router.post("/run")
async def run_synteny(req: SyntenyRunRequest):
    """提交并执行基因组共线性分析（支持 async_mode 异步入队或同步等待结果）。"""
    if len(req.genomes) < 2:
        raise HTTPException(status_code=400, detail="共线性分析至少需要选择 2 条基因组")
    manager = get_synteny_manager()
    try:
        if req.async_mode:
            return await manager.submit_task(req)
        result = await manager.run_and_wait(req)
        return {"success": True, "data": result.model_dump()}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except InterruptedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("共线性分析执行失败: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"共线性分析失败: {exc}") from exc


@router.get("/{task_id}/status")
async def get_synteny_status(task_id: str):
    """查询指定共线性分析任务的持久化状态与排队位次。"""
    manager = get_synteny_manager()
    status_info = manager.get_task_status(task_id)
    if status_info is None:
        raise HTTPException(status_code=404, detail=f"未找到共线性分析任务 {task_id}")
    return {"success": True, "data": status_info}


@router.post("/{task_id}/cancel")
async def cancel_synteny_task(task_id: str):
    """取消排队中或正在运行的共线性分析任务（并中止底层 BLAST 进程）。"""
    manager = get_synteny_manager()
    res = await manager.cancel_task(task_id)
    if res.get("status") == "not_found":
        raise HTTPException(status_code=404, detail=f"未找到可取消的共线性任务 {task_id}")
    return {"success": True, **res}


@router.post("/{task_id}/rename")
async def rename_synteny_task(task_id: str, req: SyntenyRenameRequest):
    """重命名共线性历史分析任务。"""
    manager = get_synteny_manager()
    try:
        updated = manager.rename_task(task_id, req.task_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail=f"未找到共线性分析任务 {task_id}")
    return {"success": True, "data": updated}


@router.delete("/{task_id}")
async def delete_synteny_task(task_id: str):
    """取消并彻底删除共线性任务记录与物理结果文件。"""
    manager = get_synteny_manager()
    deleted = manager.delete_task(task_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"未找到共线性分析任务 {task_id}")
    return {"success": True, "task_id": task_id}


@router.get("/{task_id}/result")
async def get_synteny_result(task_id: str):
    """获取共线性分析完整结果（支持服务重启后磁盘回读）。"""
    manager = get_synteny_manager()
    res = await run_in_threadpool(manager.get_result, task_id)
    if res is not None:
        return {"success": True, "data": res.model_dump()}
    raise HTTPException(status_code=404, detail=f"未找到共线性分析任务 {task_id}")


@router.get("/{task_id}/export/tsv")
async def export_synteny_tsv(task_id: str):
    """导出共线性区块与结构变异汇总表 (TSV)。"""
    manager = get_synteny_manager()
    tsv_text = await run_in_threadpool(manager.export_blocks_tsv, task_id)
    if tsv_text is None:
        raise HTTPException(status_code=404, detail=f"未找到共线性分析任务 {task_id}")
    return PlainTextResponse(
        content=tsv_text,
        media_type="text/tab-separated-values; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=synteny_{task_id}_blocks.tsv"},
    )


@router.get("/{task_id}/export/paf")
async def export_synteny_paf(task_id: str):
    """导出标准 PAF 12 列格式共线性区块文件。"""
    manager = get_synteny_manager()
    paf_text = await run_in_threadpool(manager.export_paf, task_id)
    if paf_text is None:
        raise HTTPException(status_code=404, detail=f"未找到共线性分析任务 {task_id}")
    return PlainTextResponse(
        content=paf_text,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename=synteny_{task_id}.paf"},
    )


@router.get("/{task_id}/export/reordered-fasta/{genome_id}")
async def export_reordered_genome_fasta(task_id: str, genome_id: str):
    """导出指定基因组经参考引导重排与定向后的 FASTA 文件。"""
    manager = get_synteny_manager()
    try:
        exported = await run_in_threadpool(manager.export_reordered_fasta, task_id, genome_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if exported is None:
        raise HTTPException(status_code=404, detail=f"未找到任务 {task_id} 中的基因组 {genome_id}")
    filename, fasta_text = exported
    return PlainTextResponse(
        content=fasta_text,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/{task_id}/extract-region")
async def extract_synteny_region(task_id: str, req: SyntenyExtractRegionRequest):
    """提取特异插入岛或倒位区段 DNA 序列（用于一键发往 BLAST 检索或局部复制）。"""
    manager = get_synteny_manager()
    try:
        fasta_text = await run_in_threadpool(
            manager.extract_region,
            task_id,
            genome_id=req.genome_id,
            start=req.start,
            end=req.end,
            contig_id=req.contig_id,
            use_reordered=req.use_reordered,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if fasta_text is None:
        raise HTTPException(status_code=404, detail=f"未找到任务 {task_id} 中的基因组 {req.genome_id}")
    return {"success": True, "data": {"fasta": fasta_text}}
