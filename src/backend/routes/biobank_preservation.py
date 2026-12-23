# -*- coding: utf-8 -*-
"""
Biobank 新规则菌毒种批量保藏、属码算号规则、批次审计与远端同步 API 路由（薄路由层）。

严禁导入 `api_server`，严格遵守单向分层依赖。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from ...core.broadcaster import broadcaster
from ..services.biobank.connectors.tencent_docs_browser import ProfileBusyError
from ..services.biobank.preservation_service import MAX_PRESERVATION_BATCHES, PreservationService

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/biobank/preservation", tags=["Biobank Preservation"])

_preservation_service_singleton: Optional[PreservationService] = None


def _get_preservation_service() -> PreservationService:
    global _preservation_service_singleton
    if _preservation_service_singleton is None:
        _preservation_service_singleton = PreservationService()
    return _preservation_service_singleton


def _raise_mapped_http(exc: Exception) -> None:
    if isinstance(exc, ProfileBusyError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, KeyError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, PermissionError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, (ValueError, FileNotFoundError)):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    logger.exception("Biobank 保藏路由异常: %s", exc)
    raise HTTPException(status_code=500, detail=str(exc)) from exc


class GenusRuleUpsertRequest(BaseModel):
    genus_code: str
    genus_cn: str
    genus_latin: str = ""
    sheet_name: Optional[str] = None
    notes: str = ""
    create_remote_sheet: bool = False
    connector_id: Optional[str] = None


class CreateRemoteGenusSheetRequest(BaseModel):
    genus_code: str
    genus_cn: str = ""
    genus_latin: str = ""
    sheet_name: Optional[str] = None
    connector_id: Optional[str] = None


class RemoteUpdateFieldsRequest(BaseModel):
    sample_code: str
    updates: Dict[str, str] = Field(default_factory=dict)
    sheet_name: Optional[str] = None
    connector_id: Optional[str] = None


class PushStrainRecordsRequest(BaseModel):
    connector_id: Optional[str] = None
    sample_codes: Optional[List[str]] = None


class GenusCodeSuggestRequest(BaseModel):
    genus_cn: str = ""
    genus_latin: str = ""
    species_cn: str = ""
    species_latin: str = ""
    category: str = "B"


class SyncGenusRulesRequest(BaseModel):
    connector_id: Optional[str] = None


class PreservationPlanRequest(BaseModel):
    connector_id: Optional[str] = None
    refresh_remote: bool = True
    items: List[Dict[str, Any]] = Field(default_factory=list)
    physical_bindings: Optional[Dict[str, Dict[str, Any]]] = None


class PreservationCommitRequest(BaseModel):
    connector_id: Optional[str] = None
    source_module: str = "manual"
    sync_to_remote: bool = True
    write_mode: Optional[str] = None
    items: List[Dict[str, Any]] = Field(default_factory=list)
    physical_bindings: Optional[Dict[str, Dict[str, Any]]] = None


class BatchPassageUpdateRequest(BaseModel):
    passage: str = ""
    only_missing: bool = True
    item_passages: Optional[Dict[str, str]] = None


class RecordsPassageBackfillRequest(BaseModel):
    passage: str = ""
    only_missing: bool = True
    scope: str = "selected"
    sample_codes: Optional[List[str]] = None
    record_ids: Optional[List[str]] = None
    item_passages: Optional[Dict[str, str]] = None


class BatchLabelInfoUpdateRequest(BaseModel):
    fields: Dict[str, str] = Field(default_factory=dict)
    only_missing: bool = True
    item_updates: Optional[Dict[str, Dict[str, str]]] = None
    sync_to_remote: bool = False
    connector_id: Optional[str] = None


class RecordsLabelInfoBackfillRequest(BaseModel):
    fields: Dict[str, str] = Field(default_factory=dict)
    only_missing: bool = True
    scope: str = "selected"
    sample_codes: Optional[List[str]] = None
    record_ids: Optional[List[str]] = None
    item_updates: Optional[Dict[str, Dict[str, str]]] = None
    sync_to_remote: bool = False
    connector_id: Optional[str] = None


class ClaimLegacyRequest(BaseModel):
    freezer_id: str
    shelf_id: str
    cabinet_id: str
    genus_code: Optional[str] = None
    rename_cabinet: bool = False


class BoxSlotRef(BaseModel):
    freezer_id: str = ""
    shelf_id: str = ""
    cabinet_id: str = ""
    drawer_id: str = ""
    box_id: str = ""
    logical_box_code: Optional[str] = None


class BoxMovePairRequest(BaseModel):
    source: BoxSlotRef
    target: BoxSlotRef


class MoveBoxesRequest(BaseModel):
    moves: List[BoxMovePairRequest] = Field(default_factory=list)
    mode: str = "move"


@router.get("/genus-rules")
async def list_genus_rules() -> Dict[str, Any]:
    svc = _get_preservation_service()
    rules = await run_in_threadpool(svc.list_genus_rules_with_stats)
    return {"rules": rules}


@router.post("/genus-rules")
async def upsert_genus_rule(
    req: GenusRuleUpsertRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        rule = await run_in_threadpool(svc.upsert_genus_rule, req.model_dump())
        remote_res = rule.get("remote_sheet_result")
        if isinstance(remote_res, dict) and remote_res.get("ok"):
            await broadcaster.broadcast("data_updated", {"module": "biobank_connectors"}, exclude_id=x_client_id)
        return {"rule": rule, "remote_sheet_result": remote_res}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/genus-rules/create-remote-sheet")
async def create_remote_genus_sheet(
    req: CreateRemoteGenusSheetRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        res = await run_in_threadpool(svc.create_remote_genus_sheet, req.model_dump())
        if res.get("ok"):
            await broadcaster.broadcast("data_updated", {"module": "biobank_connectors"}, exclude_id=x_client_id)
        return res
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/genus-rules/suggest")
async def suggest_new_genus_code(req: GenusCodeSuggestRequest) -> Dict[str, Any]:
    svc = _get_preservation_service()
    return await run_in_threadpool(
        svc.suggest_genus_rule,
        req.genus_cn,
        req.genus_latin,
        species_cn=req.species_cn,
        species_latin=req.species_latin,
        category=req.category,
    )


@router.post("/genus-rules/sync")
async def sync_genus_rules(req: Optional[SyncGenusRulesRequest] = None) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        cid = req.connector_id if req is not None else None
        return await run_in_threadpool(svc.sync_genus_rules_from_connector, cid)
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/plan")
async def plan_preservation(req: PreservationPlanRequest) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        return await run_in_threadpool(
            svc.plan_preservation,
            req.items,
            connector_id=req.connector_id,
            refresh_remote=req.refresh_remote,
            physical_bindings=req.physical_bindings,
        )
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/commit")
async def commit_preservation(
    req: PreservationCommitRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        result = await run_in_threadpool(svc.commit_preservation, req.model_dump())
        if result.get("ok", True) or result.get("partial_committed"):
            from .strains import invalidate_cache

            invalidate_cache()
            await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
            await broadcaster.broadcast("data_updated", {"module": "biobank_connectors"}, exclude_id=x_client_id)
        return result
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.get("/batches")
async def list_preservation_batches(
    limit: int = Query(MAX_PRESERVATION_BATCHES, ge=1, le=MAX_PRESERVATION_BATCHES),
) -> Dict[str, Any]:
    svc = _get_preservation_service()
    batches = await run_in_threadpool(svc.list_batches, limit)
    return {"batches": batches}


@router.get("/batches/{batch_id}")
async def get_preservation_batch(batch_id: str) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        return await run_in_threadpool(svc.get_batch, batch_id)
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/batches/{batch_id}/retry-remote")
async def retry_preservation_batch_remote(
    batch_id: str,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        res = await run_in_threadpool(svc.retry_remote_sync, batch_id)
        await broadcaster.broadcast("data_updated", {"module": "biobank_connectors"}, exclude_id=x_client_id)
        return res
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.get("/batches/{batch_id}/print-payload")
async def get_preservation_print_payload(batch_id: str) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        return await run_in_threadpool(svc.get_batch_print_payload, batch_id)
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/batches/{batch_id}/passage")
async def update_preservation_batch_passage(
    batch_id: str,
    req: BatchPassageUpdateRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        res = await run_in_threadpool(
            svc.update_batch_passage,
            batch_id,
            passage=req.passage,
            only_missing=req.only_missing,
            item_passages=req.item_passages,
        )
        from .strains import invalidate_cache

        invalidate_cache()
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
        return res
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/batches/{batch_id}/label-info")
async def update_preservation_batch_label_info(
    batch_id: str,
    req: BatchLabelInfoUpdateRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        res = await run_in_threadpool(
            svc.update_batch_label_info,
            batch_id,
            fields=req.fields,
            only_missing=req.only_missing,
            item_updates=req.item_updates,
            sync_to_remote=req.sync_to_remote,
            connector_id=req.connector_id,
        )
        from .strains import invalidate_cache

        invalidate_cache()
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
        return res
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/records/backfill-label-info")
async def backfill_records_label_info(
    req: RecordsLabelInfoBackfillRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        res = await run_in_threadpool(
            svc.backfill_records_label_info,
            fields=req.fields,
            only_missing=req.only_missing,
            scope=req.scope,
            sample_codes=req.sample_codes,
            record_ids=req.record_ids,
            item_updates=req.item_updates,
            sync_to_remote=req.sync_to_remote,
            connector_id=req.connector_id,
        )
        from .strains import invalidate_cache

        invalidate_cache()
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
        return res
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/records/backfill-passage")
async def backfill_records_passage(
    req: RecordsPassageBackfillRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        res = await run_in_threadpool(
            svc.backfill_records_passage,
            passage=req.passage,
            only_missing=req.only_missing,
            scope=req.scope,
            sample_codes=req.sample_codes,
            record_ids=req.record_ids,
            item_passages=req.item_passages,
        )
        from .strains import invalidate_cache

        invalidate_cache()
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
        return res
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/claim-legacy/preview")
async def preview_claim_legacy(req: ClaimLegacyRequest) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        return await run_in_threadpool(
            svc.preview_claim_legacy_to_freezer,
            req.freezer_id,
            req.shelf_id,
            req.cabinet_id,
            genus_code=req.genus_code,
            rename_cabinet=req.rename_cabinet,
        )
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/claim-legacy/commit")
async def commit_claim_legacy(
    req: ClaimLegacyRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        res = await run_in_threadpool(
            svc.commit_claim_legacy_to_freezer,
            req.freezer_id,
            req.shelf_id,
            req.cabinet_id,
            genus_code=req.genus_code,
            rename_cabinet=req.rename_cabinet,
        )
        from .strains import invalidate_cache

        invalidate_cache()
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
        return res
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/boxes/move/preview")
async def preview_move_freezer_boxes(req: MoveBoxesRequest) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        moves_payload = [pair.model_dump() for pair in req.moves]
        return await run_in_threadpool(svc.preview_move_boxes, moves_payload, mode=req.mode)
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/boxes/move/commit")
async def commit_move_freezer_boxes(
    req: MoveBoxesRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        moves_payload = [pair.model_dump() for pair in req.moves]
        res = await run_in_threadpool(svc.commit_move_boxes, moves_payload, mode=req.mode)
        from .strains import invalidate_cache

        invalidate_cache()
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
        return res
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/remote-update-fields")
async def update_remote_strain_fields(
    req: RemoteUpdateFieldsRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    svc = _get_preservation_service()
    try:
        res = await run_in_threadpool(svc.update_remote_strain_fields, req.model_dump())
        if res.get("ok"):
            from .strains import invalidate_cache

            invalidate_cache()
            await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
        return res
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/push-strain-records")
async def push_strain_records(
    req: PushStrainRecordsRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """将本地台账已编辑字段按主键差量回写到在线表格并回读核验。"""
    svc = _get_preservation_service()
    try:
        res = await run_in_threadpool(svc.push_strain_records_to_remote, req.model_dump())
        if res.get("ok"):
            from .strains import invalidate_cache

            invalidate_cache()
            await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
        return res
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}
