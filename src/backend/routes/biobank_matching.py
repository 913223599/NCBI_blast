# -*- coding: utf-8 -*-
"""
菌毒种库配型谱、干湿基因组联动与本地附件归档 FastAPI 路由。

严禁反向导入 api_server，保持路由薄层并将业务逻辑下沉至 services/biobank。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from ...core.broadcaster import broadcaster
from ..services.biobank.genomic_bridge import BiobankGenomicBridge
from ..services.biobank.matching_analytics import (
    build_matching_matrix,
    compute_coverage_and_set_cover,
)
from ..services.biobank.matching_similarity import compute_phenotype_similarity
from ..services.biobank.matching_store import MatchingStore
from ..services.biobank.matching_plates import (
    generate_plates,
    preview_plan,
    set_plate_void,
    submit_readings,
    update_wells,
)
from ..services.biobank.storage_archive import MAX_ATTACHMENT_BYTES, BiobankArchiveService

logger = logging.getLogger("biobank_matching")
router = APIRouter(prefix="/api/biobank", tags=["Biobank Matching"])


class BatchAssaysRequest(BaseModel):
    default_panel_id: Optional[str] = None
    defaultPanelId: Optional[str] = None
    items: List[Dict[str, Any]] = Field(default_factory=list)


class OdCurveSaveRequest(BaseModel):
    assay_id: Optional[str] = None
    assayId: Optional[str] = None
    points: List[Dict[str, Any]] = Field(default_factory=list)
    control_points: Optional[List[Dict[str, Any]]] = None
    controlPoints: Optional[List[Dict[str, Any]]] = None


class ResolveEntitiesRequest(BaseModel):
    panel_id: Optional[str] = None
    panelId: Optional[str] = None


class AutoCreateEntitiesRequest(BaseModel):
    entities: List[Dict[str, Any]] = Field(default_factory=list)


class ExperimentPreviewRequest(BaseModel):
    host_count: int = 0
    phage_count: int = 0
    capacity: int = 36
    replicate_count: int = 1
    axis: str = "host_per_plate"


class PlateWellsUpdateRequest(BaseModel):
    wells: List[Dict[str, Any]] = Field(default_factory=list)


class PlateReadingsRequest(BaseModel):
    readings: List[Dict[str, Any]] = Field(default_factory=list)


class PlateVoidRequest(BaseModel):
    notes: Optional[str] = None


def _unwrap_payload(req: Dict[str, Any]) -> Dict[str, Any]:
    nested = req.get("data")
    if isinstance(nested, dict):
        return nested
    return req


def get_matching_store() -> MatchingStore:
    from ...backend.strain_db import get_strain_db_manager

    return MatchingStore(db_path=get_strain_db_manager().db_path)


def get_genomic_bridge() -> BiobankGenomicBridge:
    from ...backend.sequence_db import get_sequence_db_manager
    from ...backend.strain_db import get_strain_db_manager

    return BiobankGenomicBridge(
        strain_db_path=get_strain_db_manager().db_path,
        seq_db_path=get_sequence_db_manager().db_path,
    )


def get_archive_service() -> BiobankArchiveService:
    from ...backend.strain_db import get_strain_db_manager

    return BiobankArchiveService(db_path=get_strain_db_manager().db_path)


# ─── 配型谱面板 CRUD ──────────────────────────────────────


@router.get("/panels")
async def list_matching_panels() -> Dict[str, Any]:
    """查询所有配型谱面板。"""
    items = await run_in_threadpool(lambda: get_matching_store().list_panels())
    return {"items": items, "total": len(items)}


@router.post("/panels")
async def create_matching_panel(
    req: Dict[str, Any],
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """创建或保存配型谱面板。"""
    payload = _unwrap_payload(req)
    try:
        saved = await run_in_threadpool(lambda: get_matching_store().upsert_panel(payload))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return {"success": True, "item": saved}


@router.put("/panels/{panel_id}")
async def update_matching_panel(
    panel_id: str,
    req: Dict[str, Any],
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """更新指定 ID 的配型谱面板。"""
    payload = dict(_unwrap_payload(req))
    payload["id"] = panel_id
    try:
        saved = await run_in_threadpool(lambda: get_matching_store().upsert_panel(payload))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return {"success": True, "item": saved}


@router.delete("/panels/{panel_id}")
async def delete_matching_panel(
    panel_id: str,
    cascade_assays: bool = Query(False),
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """删除配型谱面板（默认解绑测定记录，cascade_assays=true 时级联删除）。"""
    deleted = await run_in_threadpool(
        lambda: get_matching_store().delete_panel(panel_id, cascade_assays=cascade_assays)
    )
    if deleted:
        await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return {"success": deleted, "id": panel_id}


# ─── 配型实验设计与板/点位录入 ────────────────────────────


@router.post("/matching/experiments/preview")
async def preview_matching_experiment(req: ExperimentPreviewRequest) -> Dict[str, Any]:
    """预演实验规模（板数、点位数），不落库。"""
    return preview_plan(
        host_count=req.host_count,
        phage_count=req.phage_count,
        capacity=req.capacity,
        replicate_count=req.replicate_count,
        axis=req.axis,
    )


@router.post("/panels/{panel_id}/plates/generate")
async def generate_matching_plates(
    panel_id: str,
    req: Dict[str, Any],
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """保存实验设计（宿主×噬菌体范围、板型、容量、排布）并幂等生成板与点位。"""
    payload = _unwrap_payload(req)
    try:
        result = await run_in_threadpool(lambda: generate_plates(get_matching_store(), panel_id, payload))
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return result


@router.get("/panels/{panel_id}/plates")
async def list_matching_plates(panel_id: str) -> Dict[str, Any]:
    """列出某实验的全部板及点位指派/读数进度。"""
    items = await run_in_threadpool(lambda: get_matching_store().list_plates(panel_id))
    return {"items": items, "total": len(items)}


@router.get("/plates/{plate_id}")
async def get_matching_plate(plate_id: str) -> Dict[str, Any]:
    """查询单板详情（含点位指派与已存读数）。"""
    plate = await run_in_threadpool(lambda: get_matching_store().get_plate(plate_id))
    if plate is None:
        raise HTTPException(status_code=404, detail=f"实验板不存在: {plate_id}")
    return {"success": True, "item": plate}


@router.put("/plates/{plate_id}/wells")
async def update_matching_plate_wells(
    plate_id: str,
    req: PlateWellsUpdateRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """全量覆盖点位绑定（交换、重排与手工指派）。"""
    try:
        result = await run_in_threadpool(
            lambda: update_wells(get_matching_store(), plate_id, req.wells)
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return result


@router.post("/plates/{plate_id}/readings")
async def submit_matching_plate_readings(
    plate_id: str,
    req: PlateReadingsRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """整板读数提交：按 (板, 点位) 定位覆盖，空点位自动跳过。"""
    try:
        result = await run_in_threadpool(
            lambda: submit_readings(get_matching_store(), plate_id, req.readings)
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return result


@router.post("/plates/{plate_id}/void")
async def void_matching_plate(
    plate_id: str,
    req: PlateVoidRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """整板作废（读数保留但排除出统计）。"""
    try:
        result = await run_in_threadpool(
            lambda: set_plate_void(get_matching_store(), plate_id, req.notes)
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return result


# ─── 配型矩阵、测定批量录入与 OD 曲线 ──────────────────────


@router.get("/matching/matrix")
async def get_matching_matrix(
    panel_id: Optional[str] = None,
    metric: str = "lysis_score",
    aggregation: str = "mean",
    phage_ids: Optional[List[str]] = Query(None),
    host_species: Optional[str] = None,
    cluster_rows: bool = False,
    cluster_cols: bool = False,
) -> Dict[str, Any]:
    """获取配型谱矩阵（支持指标切换、复孔聚合、物种过滤与 UPGMA 双向聚类）。"""
    expanded_ids: List[str] = []
    for item in phage_ids or []:
        for part in item.split(","):
            if part.strip():
                expanded_ids.append(part.strip())

    try:
        return await run_in_threadpool(
            lambda: build_matching_matrix(
                get_matching_store(),
                panel_id=panel_id,
                metric=metric,
                aggregation=aggregation,
                phage_ids=expanded_ids or None,
                host_species=host_species,
                cluster_rows=cluster_rows,
                cluster_cols=cluster_cols,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/matching/assays/batch")
async def batch_upsert_assays(
    req: BatchAssaysRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """批量录入或幂等更新宿主谱测定记录。"""
    panel_id = req.default_panel_id or req.defaultPanelId
    result = await run_in_threadpool(
        lambda: get_matching_store().upsert_assays_batch(req.items, default_panel_id=panel_id)
    )
    await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return {"success": True, **result}


@router.post("/matching/assays/od-curve")
async def save_assay_od_curve(
    req: OdCurveSaveRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """计算并回写液体裂解 OD600 曲线 AUC 与抑制率。"""
    assay_id = (req.assay_id or req.assayId or "").strip()
    if not assay_id:
        raise HTTPException(status_code=400, detail="缺少测定记录 ID (assay_id)")
    ctrl = req.control_points if req.control_points is not None else req.controlPoints

    try:
        updated = await run_in_threadpool(
            lambda: get_matching_store().save_od_curve(assay_id, req.points, ctrl)
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return {"success": True, "item": updated}


# ─── 噬菌体 ⇄ 菌株裂解双向关联 ─────────────────────────


@router.get("/matching/links")
async def list_matching_lysis_links(record_id: str = Query(..., min_length=1)) -> Dict[str, Any]:
    """查询某噬菌体/菌株记录的双向裂解关联（裂解 / 被裂解）。"""
    try:
        result = await run_in_threadpool(lambda: get_matching_store().list_lysis_links(record_id))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, **result}


@router.get("/matching/links/summary")
async def get_matching_lysis_link_summary() -> Dict[str, Any]:
    """统计各记录的裂解/被裂解关联数量，供台账列表同步展示。"""
    result = await run_in_threadpool(lambda: get_matching_store().get_lysis_link_summary())
    return {"success": True, **result}


@router.post("/matching/links/batch")
async def batch_save_matching_lysis_links(
    req: Dict[str, Any],
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """登记或编辑噬菌体与菌株之间的裂解关联（按 phage+host 对去重）。"""
    payload = _unwrap_payload(req)
    try:
        result = await run_in_threadpool(lambda: get_matching_store().save_lysis_links(payload))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
    await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return {"success": True, **result}


@router.delete("/matching/links/{assay_id}")
async def delete_matching_lysis_link(
    assay_id: str,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """解除一条裂解关联。"""
    deleted = await run_in_threadpool(lambda: get_matching_store().delete_lysis_link(assay_id))
    if deleted:
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
        await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return {"success": deleted, "id": assay_id}


# ─── 实体解析、一键入库与覆盖率鸡尾酒推荐 ───────────────────


@router.post("/matching/entities/resolve")
async def resolve_matching_entities(
    req: Optional[ResolveEntitiesRequest] = None,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """自动匹配未绑定记录并按优先级回填 sample_id，返回仍待确认的实体清单。"""
    panel_id = (req.panel_id or req.panelId) if req else None
    result = await run_in_threadpool(lambda: get_matching_store().resolve_entities(panel_id=panel_id))
    if result.get("auto_linked_count", 0) > 0:
        await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return {"success": True, **result}


@router.post("/matching/entities/auto-create")
async def auto_create_missing_entities(
    req: AutoCreateEntitiesRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """将确认的未建档噬菌体/宿主一键逻辑入库并回填测定记录关联。"""
    result = await run_in_threadpool(
        lambda: get_matching_store().auto_create_missing_records(req.entities)
    )
    if result.get("created_count", 0) > 0:
        await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return {"success": True, **result}


@router.get("/matching/coverage")
async def get_matching_coverage(
    panel_id: Optional[str] = None,
    host_species: Optional[str] = None,
    min_lysis_score: int = 2,
    min_eop: float = 0.01,
) -> Dict[str, Any]:
    """计算宿主覆盖率、难治宿主清单与贪心集合覆盖鸡尾酒方案（支持按宿主种属筛选）。"""
    return await run_in_threadpool(
        lambda: compute_coverage_and_set_cover(
            get_matching_store(),
            panel_id=panel_id,
            host_species=host_species,
            min_lysis_score=min_lysis_score,
            min_eop=min_eop,
        )
    )


@router.get("/matching/similarity")
async def get_matching_similarity(
    entity_type: str = "phage",
    panel_id: Optional[str] = None,
    host_species: Optional[str] = None,
    min_lysis_score: int = 2,
    min_eop: float = 0.01,
    min_similarity: float = 0.90,
    min_shared_positives: int = 2,
) -> Dict[str, Any]:
    """基于湿实验配型数据计算噬菌体/宿主菌表型相似度与 UPGMA 分组（默认阈值 90% 可调）。"""
    try:
        return await run_in_threadpool(
            lambda: compute_phenotype_similarity(
                get_matching_store(),
                entity_type=entity_type,
                panel_id=panel_id,
                host_species=host_species,
                min_lysis_score=min_lysis_score,
                min_eop=min_eop,
                min_similarity=min_similarity,
                min_shared_positives=min_shared_positives,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ─── 干湿基因组桥接与宽表导出 ──────────────────────────────


@router.get("/matching/genomic-bridge")
async def get_matching_genomic_bridge(
    panel_id: Optional[str] = None,
    host_species: Optional[str] = None,
) -> Dict[str, Any]:
    """查询配型谱内噬菌体与宿主的基因组测序与分析任务就绪汇总（支持按宿主种属筛选）。"""
    return await run_in_threadpool(
        lambda: get_genomic_bridge().get_panel_genomic_bridge(
            panel_id=panel_id,
            host_species=host_species,
        )
    )


@router.get("/matching/export/wet-dry")
async def export_wet_dry_table(
    panel_id: Optional[str] = None,
    fmt: str = "json",
) -> Any:
    """导出标准干湿联动特征宽表（支持 json / csv / tsv）。"""
    try:
        exported = await run_in_threadpool(
            lambda: get_genomic_bridge().export_wet_dry_dataset(panel_id=panel_id, fmt=fmt)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    clean_fmt = str(exported["format"])
    if clean_fmt == "json":
        return exported

    media_type = "text/csv; charset=utf-8" if clean_fmt == "csv" else "text/tab-separated-values; charset=utf-8"
    return Response(
        content=str(exported.get("content") or ""),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="wet_dry_dataset.{clean_fmt}"'},
    )


# ─── 本地实验资料附件归档 ───────────────────────────────────


@router.get("/attachments")
async def list_biobank_attachments(
    entity_type: Optional[str] = None,
    entity_id: Optional[str] = None,
) -> Dict[str, Any]:
    """查询归档附件索引列表。"""
    items = await run_in_threadpool(
        lambda: get_archive_service().list_attachments(entity_type=entity_type, entity_id=entity_id)
    )
    return {"items": items, "total": len(items)}


@router.post("/attachments/upload")
async def upload_biobank_attachment(
    entity_type: str = Form(...),
    entity_id: str = Form(...),
    notes: Optional[str] = Form(None),
    file: UploadFile = File(...),
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """安全上传并本地归档菌毒种库实验附件。"""
    content_bytes = await file.read()
    if len(content_bytes) > MAX_ATTACHMENT_BYTES:
        raise HTTPException(status_code=400, detail="附件大小超出 50MB 上限")

    raw_filename = file.filename or ""
    try:
        saved = await run_in_threadpool(
            lambda: get_archive_service().save_attachment(
                entity_type=entity_type,
                entity_id=entity_id,
                file_name=raw_filename,
                content_bytes=content_bytes,
                notes=notes,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return {"success": True, "item": saved}


@router.get("/attachments/{attachment_id}/file")
async def download_biobank_attachment(attachment_id: str) -> FileResponse:
    """下载或预览已归档本地附件。"""
    try:
        file_path, meta = await run_in_threadpool(
            lambda: get_archive_service().resolve_attachment_file(attachment_id)
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return FileResponse(
        path=file_path,
        media_type=meta.get("mime_type") or "application/octet-stream",
        filename=meta.get("file_name") or file_path.name,
    )


@router.delete("/attachments/{attachment_id}")
async def delete_biobank_attachment(
    attachment_id: str,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """删除附件索引与本地物理文件。"""
    deleted = await run_in_threadpool(
        lambda: get_archive_service().delete_attachment(attachment_id)
    )
    if deleted:
        await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return {"success": deleted, "id": attachment_id}
