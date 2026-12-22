# -*- coding: utf-8 -*-
"""
泛基因组与多样本多维比较分析路由 (FastAPI)
"""
from __future__ import annotations

import csv
import io
import logging
from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse

from src.analysis.annotation.manager import get_annotation_manager
from src.analysis.pan_genomics.manager import get_pan_genomics_manager
from src.analysis.pan_genomics.types import PanGenomicsRenameRequest, PanGenomicsRunRequest

logger = logging.getLogger("api.analysis.pan_genomics")
router = APIRouter(prefix="/analysis/pan_genomics", tags=["PanGenomics"])


@router.get("/samples")
async def get_available_samples():
    """获取可用于泛基因组分析的系统内历史注释任务样本列表"""
    manager = get_annotation_manager()
    tasks = manager.list_history(limit=100)

    samples = []
    for t in tasks:
        if t.get("status") == "completed":
            summary = t.get("summary") or {}
            samples.append({
                "sample_id": t["task_id"],
                "sample_name": t["task_name"],
                "sample_type": t.get("sample_type", "PHAGE"),
                "cds_count": summary.get("cds_count", t.get("feature_count", 0)),
                "annotated_count": summary.get("annotated_count", 0),
                "hypothetical_count": summary.get("hypothetical_count", 0),
                "created_at": t.get("created_at", ""),
            })
    return {"success": True, "data": samples}


@router.get("/history")
async def get_pan_genomics_history(limit: int = Query(default=200, ge=1, le=500)):
    """获取泛基因组比较分析历史任务列表"""
    manager = get_pan_genomics_manager()
    return {"success": True, "data": manager.list_history(limit=limit)}


@router.get("/queue/status")
async def get_pan_genomics_queue_status():
    """获取泛基因组分析任务队列快照"""
    manager = get_pan_genomics_manager()
    return {"success": True, "data": manager.get_queue_status()}


@router.post("/queue/pause")
async def pause_pan_genomics_queue():
    """挂起泛基因组等待队列新任务派发"""
    manager = get_pan_genomics_manager()
    manager.queue.pause()
    return {"success": True, "data": manager.get_queue_status()}


@router.post("/queue/resume")
async def resume_pan_genomics_queue():
    """恢复泛基因组等待队列任务派发"""
    manager = get_pan_genomics_manager()
    manager.queue.resume()
    return {"success": True, "data": manager.get_queue_status()}


@router.post("/submit")
async def submit_pan_genomics(req: PanGenomicsRunRequest):
    """异步提交泛基因组比较分析任务至调度队列"""
    if len(req.samples) < 2:
        raise HTTPException(status_code=400, detail="泛基因组分析至少需要选择 2 个样本")

    manager = get_pan_genomics_manager()
    try:
        return await manager.submit_task(req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("泛基因组分析入队失败: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"泛基因组分析入队失败: {exc}") from exc


@router.post("/run")
async def run_pan_genomics(req: PanGenomicsRunRequest):
    """
    提交并执行多样本泛基因组与深度交叉对比分析：
    - async_mode=True：立即入队并返回 task_id 与排队位次
    - async_mode=False（默认）：通过队列非阻塞执行并等待返回完整结果
    """
    if len(req.samples) < 2:
        raise HTTPException(status_code=400, detail="泛基因组分析至少需要选择 2 个样本")

    manager = get_pan_genomics_manager()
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
        logger.error("泛基因组分析执行失败: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"泛基因组分析失败: {exc}") from exc


@router.get("/{task_id}/status")
async def get_pan_genomics_status(task_id: str):
    """查询指定泛基因组分析任务的持久化状态与排队位次"""
    manager = get_pan_genomics_manager()
    status_info = manager.get_task_status(task_id)
    if status_info is None:
        raise HTTPException(status_code=404, detail=f"未找到泛基因组分析任务 {task_id}")
    return {"success": True, "data": status_info}


@router.post("/{task_id}/cancel")
async def cancel_pan_genomics_task(task_id: str):
    """取消排队中或正在运行的泛基因组分析任务"""
    manager = get_pan_genomics_manager()
    res = await manager.cancel_task(task_id)
    if res.get("status") == "not_found":
        raise HTTPException(status_code=404, detail=f"未找到可取消的泛基因组任务 {task_id}")
    return {"success": True, **res}


@router.post("/{task_id}/rename")
async def rename_pan_genomics_task(task_id: str, req: PanGenomicsRenameRequest):
    """重命名泛基因组历史分析任务"""
    manager = get_pan_genomics_manager()
    try:
        updated = manager.rename_task(task_id, req.task_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail=f"未找到泛基因组分析任务 {task_id}")
    return {"success": True, "data": updated}


@router.delete("/{task_id}")
async def delete_pan_genomics_task(task_id: str):
    """取消并彻底删除泛基因组任务记录与结果文件"""
    manager = get_pan_genomics_manager()
    deleted = manager.delete_task(task_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"未找到泛基因组分析任务 {task_id}")
    return {"success": True, "task_id": task_id}


@router.get("/{task_id}/result")
async def get_pan_genomics_result(task_id: str):
    """获取指定任务的泛基因组分析结果（支持重启后磁盘回读）"""
    manager = get_pan_genomics_manager()
    res = manager.get_result(task_id)
    if res is not None:
        return {"success": True, "data": res.model_dump()}
    raise HTTPException(status_code=404, detail=f"未找到泛基因组分析任务 {task_id}")


@router.get("/{task_id}/export/csv")
async def export_ortholog_matrix_csv(task_id: str):
    """导出泛基因组正交家族大表 CSV"""
    manager = get_pan_genomics_manager()
    res = manager.get_result(task_id)
    if res is None:
        raise HTTPException(status_code=404, detail=f"未找到泛基因组任务 {task_id}")

    sample_ids = list(res.sample_names.keys())
    sample_headers = [res.sample_names[sid] for sid in sample_ids]

    output = io.StringIO()
    writer = csv.writer(output)

    writer.writerow([
        "Ortholog_Group",
        "Cluster_Type",
        "Category",
        "Representative_Product",
        "Sample_Count",
        "Total_Genes",
    ] + sample_headers)

    for cl in res.clusters:
        sample_genes_map: dict[str, list[str]] = {sid: [] for sid in sample_ids}
        for g in cl.genes:
            sample_genes_map[g.sample_id].append(f"{g.locus_tag} ({g.product})")

        row = [
            cl.group_id,
            cl.cluster_type,
            cl.category,
            cl.representative_product,
            cl.sample_count,
            cl.total_genes,
        ]
        for sid in sample_ids:
            row.append("; ".join(sample_genes_map[sid]) if sample_genes_map[sid] else "-")

        writer.writerow(row)

    csv_text = output.getvalue()
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=pan_genomics_{task_id}.csv"},
    )
