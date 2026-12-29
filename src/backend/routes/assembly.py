# -*- coding: utf-8 -*-
"""
Assembly API Routes - 基因组拼接后端接口模块 (薄路由层)
提供任务提交、队列调度、实时进度遥测、指标查询与产物导出接口。
"""

import asyncio
import json
import logging
import shutil
import time
from pathlib import Path
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, Response

from ...assembly.manager import AssemblyManager
from ...core.broadcaster import broadcaster
from ..services.assembly_metrics_service import (
    _extract_contig_depth,
    _read_fastp_total_bases,
    build_assembly_result_payload,
    extract_single_contig_fasta,
    find_assembly_fasta,
    heal_assembly_history_items,
    parse_assembly_fasta_metrics,
)
from ...core.assembly_db import assembly_db
from ..utils.assembly_report import AssemblyReportParser
from ..utils.assembly_report_export import ReportExporter
from ...core.assembly_storage import AssemblyStorage
from ..utils.persistent_queue import persistent_queue as assembly_queue
from ..utils.response import BioResponse

logger = logging.getLogger("Assembly.Routes")
_DEPTH_BACKFILL_LOCKS: Dict[str, asyncio.Lock] = {}

_project_root = Path(__file__).resolve().parent.parent.parent.parent
manager = AssemblyManager(_project_root)

router = APIRouter(prefix="/assembly", tags=["assembly"])

__all__ = [
    "router",
    "manager",
    "execute_assembly_pipeline",
    "find_assembly_fasta",
    "parse_assembly_fasta_metrics",
    "_extract_contig_depth",
    "_read_fastp_total_bases",
]


async def execute_assembly_pipeline(payload: Dict[str, Any]):
    """持久化串行队列的消费者处理器函数"""
    task_id = payload.get("task_id")
    sample_type = payload.get("sample_type", "BACTERIA")
    config = payload.get("config", {})

    r1_input = payload.get("r1") or config.get("r1") or config.get("params", {}).get("r1")
    r2_input = payload.get("r2") or config.get("r2") or config.get("params", {}).get("r2")
    long_reads_input = payload.get("long_reads") or config.get("long_reads") or config.get("params", {}).get("long_reads")

    files = payload.get("files") or config.get("files") or []
    if not r1_input and files:
        r1_input = files[0]
        if len(files) > 1:
            r2_input = files[1]
        if len(files) > 2 and not long_reads_input:
            long_reads_input = files[2]

    if long_reads_input:
        config["long_reads"] = str(long_reads_input)

    logger.info(f"队列调度执行任务: {task_id} | R1={r1_input} | R2={r2_input} | LR={long_reads_input}")
    await manager.run_pipeline(
        task_id=task_id,
        sample_type=sample_type,
        r1_input=r1_input,
        r2_input=r2_input,
        long_reads_input=long_reads_input,
        config=config,
    )


@router.post("/run")
async def run_assembly_job(payload: Dict[str, Any]):
    """提交基因组组装任务至持久化队列"""
    await assembly_queue.ensure_workers_started(execute_assembly_pipeline)
    task_id = payload.get("task_id")
    if not task_id:
        task_id = f"Assembly_{int(time.time() * 1000)}"
        payload["task_id"] = task_id

    AssemblyStorage.get_task_dir(task_id)

    sample_id = payload.get("sample_id", "Unknown")
    name = payload.get("name", "Assembly Task")
    sample_type = payload.get("sample_type", "BACTERIA")
    tech = payload.get("tech", "ILLUMINA")
    config = payload.get("config", {})
    assembly_db.create_task(task_id, name, sample_id, sample_type, tech, config)

    was_busy = (
        assembly_queue.current_task_id is not None
        or assembly_queue.get_queue_size() > 0
        or assembly_queue.is_paused
    )
    if was_busy:
        assembly_db.update_task_progress(task_id, "排队等待中", 0.0, "queued")

    await assembly_queue.add_task(payload)

    is_running_now = assembly_queue.current_task_id == task_id
    waiting_pos = assembly_queue.get_queue_position(task_id)
    is_busy_now = (not is_running_now) and bool(
        was_busy
        or assembly_queue.is_paused
        or (assembly_queue.current_task_id is not None and assembly_queue.current_task_id != task_id)
        or waiting_pos > 1
    )
    return BioResponse.ok({
        "message": "Task queued successfully" if is_busy_now else "Task started successfully",
        "task_id": task_id,
        "status": "queued" if is_busy_now else "running",
        "is_busy": is_busy_now,
        "is_paused": assembly_queue.is_paused,
        "queue_position": max(1, waiting_pos) if is_busy_now else 0,
    })


@router.get("/engines")
async def get_assembly_engines():
    """查询可用基因组拼接引擎清单（NGCS 内置引擎与 SPAdes 托管/系统引擎状态）"""
    from ...assembly.spades.manager import get_spades_manager
    from ...assembly.utils.path_resolver import resolve_ngcs_native_binary

    spades_status = await asyncio.to_thread(get_spades_manager().get_status, probe_version=True, use_cache=True)
    native_bin = resolve_ngcs_native_binary("ngcs_cxx_engine")
    return BioResponse.ok({
        "default_engine": "ngcs",
        "engines": [
            {
                "id": "ngcs",
                "name": "NGCS",
                "label": "NGCS 内置引擎",
                "ready": True,
                "installed": True,
                "version": "C++20" if native_bin is not None else "Python",
                "native_ready": native_bin is not None,
                "supported_techs": ["ILLUMINA", "NANOPORE", "PACBIO_HIFI", "HYBRID"],
                "description": "项目内置高速拼接引擎，全面支持二代短读长、三代长读长与混合组装。",
            },
            {
                "id": "spades",
                "name": "SPAdes",
                "label": "SPAdes 拼接引擎",
                "ready": bool(spades_status.get("ready")),
                "installed": bool(spades_status.get("installed")),
                "version": str(spades_status.get("version") or ""),
                "recommended_version": str(spades_status.get("recommended_version") or "4.3.0"),
                "source": str(spades_status.get("source") or "none"),
                "exec_mode": str(spades_status.get("exec_mode") or "none"),
                "supports_frugal": bool(spades_status.get("supports_frugal")),
                "wsl_available": bool(spades_status.get("wsl_available")),
                "hint": str(spades_status.get("hint") or ""),
                "supported_techs": ["ILLUMINA", "HYBRID"],
                "description": "经典多 K-mer De Bruijn 拼接引擎（推荐 v4.3.0+，支持 isolate/careful/meta/plasmid 与 --frugal 省内存模式）。",
            },
        ],
    })


@router.get("/history")
async def get_assembly_history():
    """获取拼接任务历史列表 (带自动健康检查与历史数据自愈)"""
    history = assembly_db.get_history(limit=100)
    healed = heal_assembly_history_items(history, assembly_db_obj=assembly_db, storage_cls=AssemblyStorage)
    return BioResponse.ok(healed)


@router.get("/status/{task_id}")
async def get_assembly_status(task_id: str):
    """查询指定任务的当前状态与进度"""
    task = assembly_db.get_task(task_id)
    if not task:
        return BioResponse.fail("Task not found")

    queue_pos = assembly_queue.get_queue_position(task_id)
    if task.get("results") and isinstance(task["results"], str):
        try:
            task["results"] = json.loads(task["results"])
        except Exception as exc:
            logger.debug("解析任务 results JSON 失败 (%s): %s", task_id, exc)
    if task.get("config") and isinstance(task["config"], str):
        try:
            task["config"] = json.loads(task["config"])
        except Exception as exc:
            logger.debug("解析任务 config JSON 失败 (%s): %s", task_id, exc)

    task["queue_position"] = queue_pos
    return BioResponse.ok(task)


@router.get("/result/{task_id}")
async def get_assembly_result(task_id: str):
    """获取组装结果指标与产物路径 (Manifest 与 FASTA 深度融合版)"""
    clean_id = _validate_clean_task_id(task_id)
    task_dir = AssemblyStorage.get_task_dir(clean_id)
    if not task_dir.exists():
        return BioResponse.fail("Task directory not found")

    task = assembly_db.get_task(clean_id) or {}
    payload = await build_assembly_result_payload(
        clean_id,
        task,
        task_dir,
        assembly_db_obj=assembly_db,
        depth_locks=_DEPTH_BACKFILL_LOCKS,
    )
    return BioResponse.ok(payload)


@router.get("/download/{task_id}")
async def download_assembly_fasta(task_id: str):
    """一键下载组装产物 FASTA"""
    clean_id = _validate_clean_task_id(task_id)
    task_dir = AssemblyStorage.get_task_dir(clean_id)
    asm_fasta = find_assembly_fasta(clean_id, task_dir)
    if not asm_fasta or not asm_fasta.exists():
        raise HTTPException(status_code=404, detail="Assembly FASTA file not found")

    task = assembly_db.get_task(clean_id) or {}
    safe_name = (task.get("name") or clean_id).replace(" ", "_").replace('"', "").replace("\r", "").replace("\n", "")
    return FileResponse(
        path=str(asm_fasta),
        filename=f"{safe_name}_assembly.fasta",
        media_type="application/octet-stream",
    )


@router.get("/download/{task_id}/standardized")
async def download_standardized_phage_fasta(task_id: str):
    """下载 W4.1 起点标准化与 DTR 裁剪后的噬菌体组装 FASTA"""
    clean_id = _validate_clean_task_id(task_id)
    task_dir = AssemblyStorage.get_task_dir(clean_id).resolve()
    std_fasta = task_dir / "assembly_phage_standardized.fasta"
    if not std_fasta.is_file() or std_fasta.stat().st_size == 0:
        raise HTTPException(status_code=404, detail="Standardized phage assembly FASTA not found")

    task = assembly_db.get_task(clean_id) or {}
    safe_name = (task.get("name") or clean_id).replace(" ", "_")
    return FileResponse(
        path=str(std_fasta),
        filename=f"{safe_name}_phage_standardized.fasta",
        media_type="application/octet-stream",
    )


@router.get("/download/{task_id}/contig/{contig_name}")
async def download_single_contig(task_id: str, contig_name: str):
    """单独下载指定 Contig 的 FASTA 文件 (流式切片提取)"""
    clean_id = _validate_clean_task_id(task_id)
    task_dir = AssemblyStorage.get_task_dir(clean_id)
    asm_fasta = find_assembly_fasta(clean_id, task_dir)
    if not asm_fasta or not asm_fasta.exists():
        raise HTTPException(status_code=404, detail="Assembly FASTA file not found")

    extracted = extract_single_contig_fasta(asm_fasta, contig_name)
    if extracted is None:
        clean_target = contig_name.strip().lstrip(">")
        raise HTTPException(status_code=404, detail=f"Contig '{clean_target}' not found")

    clean_target, fasta_content = extracted
    task = assembly_db.get_task(clean_id) or {}
    safe_task_name = (task.get("name") or clean_id).replace(" ", "_").replace('"', "").replace("\r", "").replace("\n", "")
    safe_contig_name = clean_target.replace("/", "_").replace("\\", "_").replace('"', "").replace("\r", "").replace("\n", "")
    download_filename = f"{safe_task_name}_{safe_contig_name}.fasta"
    return Response(
        content=fasta_content.encode("utf-8"),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{download_filename}"'},
    )


def _validate_clean_task_id(task_id: str) -> str:
    clean_id = (task_id or "").strip()
    if not clean_id or clean_id in (".", "..") or any(sep in clean_id for sep in ("/", "\\", "..", "\x00", ":")):
        raise HTTPException(status_code=400, detail=f"非法的任务 ID: {task_id}")
    return clean_id


@router.post("/report/{task_id:path}/export")
@router.get("/report/{task_id:path}/export")
async def export_assembly_report_html(task_id: str):
    """生成并落盘自包含 HTML 诊断报告文件。"""
    clean_id = _validate_clean_task_id(task_id)
    task_dir = AssemblyStorage.get_task_dir(clean_id).resolve()
    if not task_dir.exists():
        raise HTTPException(status_code=404, detail="Task directory not found")

    report_data = await asyncio.to_thread(AssemblyReportParser(task_dir).generate_report)
    out_path = await asyncio.to_thread(ReportExporter(task_dir).export_html, report_data)
    return BioResponse.ok({
        "task_id": clean_id,
        "report_path": str(out_path),
        "filename": out_path.name,
    })


@router.get("/report/{task_id:path}")
async def get_assembly_report(task_id: str):
    """解析并返回基因组拼接结构化诊断报告（包含 CheckV 质量评估）。"""
    clean_id = _validate_clean_task_id(task_id)
    task_dir = AssemblyStorage.get_task_dir(clean_id).resolve()
    if not task_dir.exists():
        raise HTTPException(status_code=404, detail="Task directory not found")

    report_data = await asyncio.to_thread(AssemblyReportParser(task_dir).generate_report)
    return BioResponse.ok({"task_id": clean_id, "report": report_data})


@router.post("/open-folder/{task_id}")
async def open_task_folder(task_id: str, request: Request):
    """在系统资源管理器中高亮定位组装产物所在目录（仅允许本机回环客户端）"""
    from ..services.local_desktop_service import ensure_loopback_request, open_local_folder_safe

    ensure_loopback_request(request, action_label="打开组装产物目录")
    clean_id = _validate_clean_task_id(task_id)

    task_dir = AssemblyStorage.get_task_dir(clean_id).resolve()
    run_dir = task_dir / "assembly_run"
    target_dir = run_dir if run_dir.exists() else task_dir
    if not target_dir.exists():
        alt_dirs = list(task_dir.glob("**/assembly.fasta"))
        if alt_dirs:
            target_dir = alt_dirs[0].parent
    if not target_dir.exists():
        return BioResponse.fail("产物目录不存在")

    asm_fasta = target_dir / "assembly.fasta"
    try:
        open_local_folder_safe(target_dir, select_file=asm_fasta if asm_fasta.exists() else None)
        return BioResponse.ok({"message": "已打开产物目录", "path": str(target_dir)})
    except Exception as e:
        logger.warning("打开组装产物目录失败 (%s): %s", target_dir, e)
        return BioResponse.fail(f"打开目录失败: {e}")


@router.post("/stop/{task_id}")
async def stop_assembly_task(task_id: str):
    """取消/终止组装任务"""
    assembly_queue.mark_cancelled(task_id)
    assembly_queue.remove_task_from_queue(task_id)
    stopped_id = manager.stop_task(task_id)
    await broadcaster.broadcast("assembly_progress", {
        "task_id": task_id,
        "step": "已由用户手动终止",
        "progress": 0,
        "status": "aborted",
    })
    await assembly_queue._safe_broadcast_status()
    return BioResponse.ok({"message": f"Task {task_id} stopped", "stopped_id": stopped_id})


@router.delete("/tasks/{task_id}")
async def delete_assembly_task(task_id: str):
    """删除拼接任务记录与物理文件"""
    clean_id = _validate_clean_task_id(task_id)
    assembly_queue.mark_cancelled(clean_id)
    assembly_queue.remove_task_from_queue(clean_id)
    assembly_db.delete_task(clean_id)
    task_dir = AssemblyStorage.get_task_dir(clean_id)
    if task_dir.exists():
        shutil.rmtree(task_dir, ignore_errors=True)
    return BioResponse.ok(f"Task {clean_id} and its files have been removed.")


@router.post("/queue/pause")
async def pause_assembly_queue():
    """挂起拼接队列等待中任务派发"""
    assembly_queue.pause()
    return BioResponse.ok(assembly_queue.get_queue_snapshot())


@router.post("/queue/resume")
async def resume_assembly_queue():
    """恢复拼接队列任务派发"""
    assembly_queue.resume()
    return BioResponse.ok(assembly_queue.get_queue_snapshot())


@router.get("/queue")
async def get_assembly_queue_status():
    """获取当前队列状态（与 WS assembly_queue_status 共享权威快照）"""
    snap = assembly_queue.get_queue_snapshot()
    return BioResponse.ok({
        "running_task": snap["running_task"],
        "waiting_count": snap["waiting_count"],
        "waiting_tasks": snap["waiting_tasks"],
        "is_busy": snap["is_busy"],
        "paused": snap["paused"],
        "current_task_id": snap["current_task_id"],
    })
