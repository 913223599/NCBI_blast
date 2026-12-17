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
from ..services.biobank.genomic_features import GenomicFeatureService
from ..services.biobank.infection_predictor import (
    infer_target_from_panel_readings,
    predict_host_range_for_genomic_phage,
    predict_matrix_gap_candidates,
)
from ..services.biobank.matching_analytics import (
    build_matching_matrix,
    compute_coverage_and_set_cover,
    evaluate_custom_cocktail_coverage,
)
from ..services.biobank.matching_similarity import compute_phenotype_similarity
from ..services.biobank.matching_store import MatchingStore
from ..services.biobank.rbp_homology import RbpHomologyService
from ..services.biobank.sentinel_panel_designer import (
    design_cold_start_panel,
    design_sentinel_panel,
)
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


class SentinelPanelRequest(BaseModel):
    target_role: str = "phage"
    mode: str = "hybrid"
    panel_id: Optional[str] = None
    host_species: Optional[str] = None
    max_panel_size: Optional[int] = Field(default=None, ge=1, le=30)
    min_lysis_score: int = Field(default=2, ge=0, le=5)
    min_eop: float = Field(default=0.01, ge=0.0)
    min_similarity: float = Field(default=0.90, ge=0.5, le=1.0)
    min_shared_positives: int = Field(default=2, ge=1, le=20)
    anchor_only: bool = True
    redundancy: int = Field(default=1, ge=1, le=3)
    prefer_sequenced: bool = False
    locked_probe_ids: List[str] = Field(default_factory=list)
    compute_loo: bool = True


class ColdStartPanelRequest(BaseModel):
    genus_filter: Optional[str] = None
    species_filter: List[str] = Field(default_factory=list)
    max_panel_size: Optional[int] = Field(default=None, ge=1, le=40)
    prefer_sequenced: bool = False


class SentinelInferRequest(BaseModel):
    probe_readings: Dict[str, Any] = Field(default_factory=dict)
    target_role: str = "phage"
    panel_id: Optional[str] = None
    host_species: Optional[str] = None
    min_lysis_score: int = Field(default=2, ge=0, le=5)
    min_eop: float = Field(default=0.01, ge=0.0)
    min_similarity: float = Field(default=0.85, ge=0.5, le=1.0)
    top_neighbors_k: int = Field(default=5, ge=1, le=20)


class GapPredictRequest(BaseModel):
    panel_id: Optional[str] = None
    host_species: Optional[str] = None
    min_lysis_score: int = Field(default=2, ge=0, le=5)
    min_eop: float = Field(default=0.01, ge=0.0)
    min_similarity: float = Field(default=0.50, ge=0.5, le=1.0)
    min_support_neighbors: int = Field(default=1, ge=1, le=20)
    min_shared_tested: int = Field(default=3, ge=1, le=20)
    limit: int = Field(default=200, ge=1, le=300)
    include_genomic_prior: bool = True
    use_genomic_fusion: bool = True
    min_rbp_similarity: float = Field(default=0.45, ge=0.3, le=1.0)


class CustomCoverageRequest(BaseModel):
    phage_ids: List[str] = Field(default_factory=list)
    host_names: Optional[List[str]] = None
    panel_id: Optional[str] = None
    host_species: Optional[str] = None
    min_lysis_score: int = Field(default=2, ge=0, le=5)
    min_eop: float = Field(default=0.01, ge=0.0)


class BridgeApplyLinksRequest(BaseModel):
    links: List[Dict[str, Any]] = Field(default_factory=list)


class ManualBridgeLinkRequest(BaseModel):
    sample_id: str
    module: str = "annotation"
    task_id: str


class GenomicFeatureSyncRequest(BaseModel):
    force_refresh: bool = False
    prefer_blast: bool = True


class PredictNewPhageRequest(BaseModel):
    phage_sample_id: Optional[str] = None
    task_id: Optional[str] = None
    task_module: str = "annotation"
    panel_id: Optional[str] = None
    host_species: Optional[str] = None
    min_lysis_score: int = Field(default=2, ge=0, le=5)
    min_eop: float = Field(default=0.01, ge=0.0)
    min_rbp_similarity: float = Field(default=0.40, ge=0.3, le=1.0)
    limit: int = Field(default=80, ge=1, le=300)
    prefer_blast: bool = True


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


# ─── 反向筛选组盘、指纹推断与空白格协同预测 ──────────────────────────────


@router.post("/matching/sentinel-panel")
async def create_sentinel_panel(req: SentinelPanelRequest) -> Dict[str, Any]:
    """根据已有配型矩阵计算反向筛选代表组合（支持分批骨干、同簇平替与 LOO 盲测）。"""
    try:
        return await run_in_threadpool(
            lambda: design_sentinel_panel(
                get_matching_store(),
                target_role=req.target_role,
                mode=req.mode,
                panel_id=req.panel_id,
                host_species=req.host_species,
                max_panel_size=req.max_panel_size,
                min_lysis_score=req.min_lysis_score,
                min_eop=req.min_eop,
                min_similarity=req.min_similarity,
                min_shared_positives=req.min_shared_positives,
                anchor_only=req.anchor_only,
                redundancy=req.redundancy,
                prefer_sequenced=req.prefer_sequenced,
                locked_probe_ids=req.locked_probe_ids,
                compute_loo=req.compute_loo,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/matching/sentinel-cold-start")
async def create_cold_start_panel(req: ColdStartPanelRequest) -> Dict[str, Any]:
    """面向尚无配型数据的新菌群执行冷启动表型多样性选盘。"""
    try:
        return await run_in_threadpool(
            lambda: design_cold_start_panel(
                get_matching_store(),
                genus_filter=req.genus_filter,
                species_filter=req.species_filter,
                max_panel_size=req.max_panel_size,
                prefer_sequenced=req.prefer_sequenced,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/matching/sentinel-infer")
async def infer_from_sentinel_readings(req: SentinelInferRequest) -> Dict[str, Any]:
    """依据少量代表探针实测点滴读数反推表型相似簇及未测宿主预测结果。"""
    try:
        return await run_in_threadpool(
            lambda: infer_target_from_panel_readings(
                get_matching_store(),
                probe_readings=req.probe_readings,
                target_role=req.target_role,
                panel_id=req.panel_id,
                host_species=req.host_species,
                min_lysis_score=req.min_lysis_score,
                min_eop=req.min_eop,
                min_similarity=req.min_similarity,
                top_neighbors_k=req.top_neighbors_k,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/matching/custom-coverage")
async def evaluate_custom_matching_coverage(req: CustomCoverageRequest) -> Dict[str, Any]:
    """针对用户手动选择的噬菌体组合与目标宿主范围，实时测算覆盖率、双重保险率与单株独家贡献。"""
    return await run_in_threadpool(
        lambda: evaluate_custom_cocktail_coverage(
            get_matching_store(),
            phage_ids=req.phage_ids,
            host_names=req.host_names,
            panel_id=req.panel_id,
            host_species=req.host_species,
            min_lysis_score=req.min_lysis_score,
            min_eop=req.min_eop,
        )
    )


@router.post("/matching/predict-gaps")
async def predict_matching_gaps(req: GapPredictRequest) -> Dict[str, Any]:
    """预测配型矩阵中未测空白格的高潜阳性候选对（支持融合 RBP 尾丝同源与宿主防御/抗防御）。"""
    return await run_in_threadpool(
        lambda: predict_matrix_gap_candidates(
            get_matching_store(),
            panel_id=req.panel_id,
            host_species=req.host_species,
            min_lysis_score=req.min_lysis_score,
            min_eop=req.min_eop,
            min_similarity=req.min_similarity,
            min_support_neighbors=req.min_support_neighbors,
            min_shared_tested=req.min_shared_tested,
            limit=req.limit,
            include_genomic_prior=req.include_genomic_prior,
            use_genomic_fusion=req.use_genomic_fusion,
            min_rbp_similarity=req.min_rbp_similarity,
        )
    )


@router.post("/matching/predict-new-phage")
async def predict_new_phage_host_range(req: PredictNewPhageRequest) -> Dict[str, Any]:
    """针对零点板新测序噬菌体样本或独立已完成注释/结构任务，基于 RBP 尾丝同源与宿主防御预测可裂解宿主谱。"""
    try:
        return await run_in_threadpool(
            lambda: predict_host_range_for_genomic_phage(
                get_matching_store(),
                bridge=get_genomic_bridge(),
                phage_sample_id=req.phage_sample_id,
                task_id=req.task_id,
                task_module=req.task_module,
                panel_id=req.panel_id,
                host_species=req.host_species,
                min_lysis_score=req.min_lysis_score,
                min_eop=req.min_eop,
                min_rbp_similarity=req.min_rbp_similarity,
                limit=req.limit,
                prefer_blast=req.prefer_blast,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/matching/bridge-candidates")
async def get_genomic_link_candidates() -> Dict[str, Any]:
    """嗅探尚未关联至菌毒种台账的已完成基因组注释与结构分析任务候选。"""
    return await run_in_threadpool(lambda: get_genomic_bridge().scan_link_candidates())


@router.post("/matching/bridge-links")
async def apply_genomic_link_candidates(
    req: BridgeApplyLinksRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """批量写入经确认的样本与基因组任务关联记录，并同步刷新受影响样本的尾丝/防御特征缓存。"""
    res = await run_in_threadpool(
        lambda: get_genomic_bridge().apply_link_candidates(req.links, refresh_features=True)
    )
    if res.get("linked_count", 0) > 0:
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
        await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return {"success": True, **res}


@router.post("/matching/bridge-links/manual")
async def bind_manual_genomic_link(
    req: ManualBridgeLinkRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """手动将库内指定样本绑定至已完成的基因组注释、结构分析、前噬菌体或组装任务。"""
    try:
        res = await run_in_threadpool(
            lambda: get_genomic_bridge().bind_manual_link(
                sample_id=req.sample_id,
                module=req.module,
                task_id=req.task_id,
                refresh_features=True,
            )
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if res.get("linked"):
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
        await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return {"success": True, **res}


@router.get("/matching/genomic-features/status")
async def get_genomic_features_status() -> Dict[str, Any]:
    """查询已提取的 RBP 尾丝蛋白与防御系统缓存统计及可绑定的已完成分析任务清单。"""
    def _build() -> Dict[str, Any]:
        bridge = get_genomic_bridge()
        feat_svc = GenomicFeatureService(bridge=bridge)
        rbp_svc = RbpHomologyService(feature_service=feat_svc)
        all_feats = feat_svc.get_all_cached_features()
        phages_with_rbp = sum(1 for f in all_feats.values() if f.get("rbp_proteins"))
        hosts_with_defense = sum(
            1
            for f in all_feats.values()
            if f.get("defense_systems") or (f.get("defense_scan_status") == "completed" and f.get("sample_type", "").lower() != "phage")
        )
        engine, _, _ = rbp_svc.detect_engine()
        return {
            "success": True,
            "engine": engine,
            "total_cached_samples": len(all_feats),
            "phages_with_rbp": phages_with_rbp,
            "hosts_with_defense": hosts_with_defense,
            "homology_pairs_cached": len(rbp_svc.get_all_cached_pairs()),
            "available_tasks": bridge.list_linkable_tasks(limit=200),
        }

    return await run_in_threadpool(_build)


@router.post("/matching/genomic-features/sync")
async def sync_genomic_features_and_rbp(
    req: Optional[GenomicFeatureSyncRequest] = None,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """增量提取已关联样本的 RBP 尾丝蛋白与防御/抗防御特征，并更新 RBP 同源比对缓存。"""
    force_refresh = bool(req.force_refresh) if req else False
    prefer_blast = bool(req.prefer_blast) if req else True

    def _run() -> Dict[str, Any]:
        bridge = get_genomic_bridge()
        feat_svc = GenomicFeatureService(bridge=bridge)
        feat_res = feat_svc.sync_all_linked_features(force_refresh=force_refresh)
        rbp_svc = RbpHomologyService(feature_service=feat_svc, prefer_blast=prefer_blast)
        rbp_res = rbp_svc.sync_pairwise_homology(force_refresh=force_refresh)
        return {
            "success": True,
            **feat_res,
            "engine": rbp_res["engine"],
            "computed_pairs": rbp_res["computed_pairs"],
            "homology_pairs_cached": rbp_res["homology_pairs_cached"],
        }

    result = await run_in_threadpool(_run)
    await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id)
    return result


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
