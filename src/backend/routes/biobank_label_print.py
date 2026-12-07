# -*- coding: utf-8 -*-
"""
Biobank 斑马标签打印 API 路由（薄路由层，严禁导入 api_server）。
"""
from __future__ import annotations

import logging
import urllib.parse
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, File, Header, HTTPException, Query, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ...core.broadcaster import broadcaster
from ..services.biobank.label_print import LabelPrintService, LabelSpec

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/biobank/label-print", tags=["Biobank Label Print"])

_label_print_service_singleton: Optional[LabelPrintService] = None


def _get_service() -> LabelPrintService:
    global _label_print_service_singleton
    if _label_print_service_singleton is None:
        _label_print_service_singleton = LabelPrintService()
    return _label_print_service_singleton


def _raise_mapped_http(exc: Exception) -> None:
    if isinstance(exc, KeyError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, (ValueError, FileNotFoundError)):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    logger.exception("标签打印路由异常: %s", exc)
    raise HTTPException(status_code=500, detail=str(exc)) from exc


class PrinterActionRequest(BaseModel):
    printer_name: str = "ZDesigner GT820 (ZPL)"
    spec: Optional[LabelSpec] = None


class DirectPrintRequest(BaseModel):
    printer_name: str = "ZDesigner GT820 (ZPL)"
    template_id: str = "cryovial_2ml_dm"
    mode: str = "dual_sequential"
    items: List[Dict[str, Any]] = Field(default_factory=list)
    elements: Optional[List[Dict[str, Any]]] = None
    spec: Optional[LabelSpec] = None
    preservation_batch_id: Optional[str] = None


class BatchSequenceRequest(BaseModel):
    printer_name: str = "ZDesigner GT820 (ZPL)"
    template_id: str = "serial_sn"
    prefix: str = "SN-"
    start_num: int = 1
    count: int = Field(default=10, ge=1, le=50000)
    step: int = 1
    digits: int = Field(default=4, ge=1, le=12)
    suffix: str = ""
    extra_fields: Dict[str, Any] = Field(default_factory=dict)
    mode: str = "dual_sequential"
    elements: Optional[List[Dict[str, Any]]] = None
    spec: Optional[LabelSpec] = None


class BatchRecordsPrintRequest(BaseModel):
    printer_name: str = "ZDesigner GT820 (ZPL)"
    template_id: str = "cryovial_2ml_dm"
    records: List[Dict[str, Any]] = Field(default_factory=list)
    copies: int = Field(default=1, ge=1, le=1000)
    repeat_mode: str = "item_first"
    mode: str = "dual_sequential"
    elements: Optional[List[Dict[str, Any]]] = None
    spec: Optional[LabelSpec] = None
    preservation_batch_id: Optional[str] = None


class SaveTemplateRequest(BaseModel):
    id: Optional[str] = None
    name: str
    description: str = ""
    media_spec_id: Optional[str] = None
    fields: List[Dict[str, Any]] = Field(default_factory=list)
    elements: List[Dict[str, Any]] = Field(default_factory=list)


class PreviewRenderRequest(BaseModel):
    template_id: str = "cryovial_2ml_dm"
    left_data: Optional[Dict[str, Any]] = None
    right_data: Optional[Dict[str, Any]] = None
    custom_elements: Optional[List[Dict[str, Any]]] = None
    spec: Optional[LabelSpec] = None


class StrainRecordsBuildRequest(BaseModel):
    record_ids: List[str] = Field(default_factory=list)
    expand_tubes: bool = True


class ResolveLatinNamesRequest(BaseModel):
    names: List[str] = Field(default_factory=list)


@router.get("/printers")
async def list_printers() -> Dict[str, Any]:
    svc = _get_service()
    data = await run_in_threadpool(svc.list_printers)
    return {"status": "success", **data}


@router.post("/printers/calibrate")
async def calibrate_printer(req: PrinterActionRequest) -> Dict[str, Any]:
    svc = _get_service()
    return await run_in_threadpool(svc.calibrate_printer, req.printer_name)


@router.post("/print/test")
async def print_test_page(req: PrinterActionRequest) -> Dict[str, Any]:
    svc = _get_service()
    return await run_in_threadpool(svc.print_test_page, req.printer_name, req.spec)


@router.get("/templates")
async def list_templates() -> Dict[str, Any]:
    svc = _get_service()
    templates = await run_in_threadpool(svc.list_templates)
    return {"status": "success", "data": templates}


@router.get("/templates/{template_id}")
async def get_template_detail(template_id: str) -> Dict[str, Any]:
    svc = _get_service()
    tpl = await run_in_threadpool(svc.get_template, template_id)
    if tpl is None:
        raise HTTPException(status_code=404, detail="模板不存在")
    return {"status": "success", "data": tpl}


@router.post("/templates")
async def save_template(req: SaveTemplateRequest) -> Dict[str, Any]:
    svc = _get_service()
    try:
        saved = await run_in_threadpool(svc.save_template, req.model_dump())
        return {"status": "success", "message": "模板保存成功", "data": saved}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.delete("/templates/{template_id}")
async def delete_template(template_id: str) -> Dict[str, Any]:
    svc = _get_service()
    try:
        ok = await run_in_threadpool(svc.delete_template, template_id)
        if not ok:
            raise HTTPException(status_code=400, detail="内置模板不允许删除或模板不存在")
        return {"status": "success", "message": "自定义模板已删除"}
    except HTTPException:
        raise
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.get("/templates/{template_id}/sample-file")
async def download_sample_file(template_id: str) -> Response:
    svc = _get_service()
    try:
        filename, file_bytes = await run_in_threadpool(svc.generate_sample_excel, template_id)
        encoded = urllib.parse.quote(filename)
        headers = {
            "Content-Disposition": f"attachment; filename*=UTF-8''{encoded}",
            "Access-Control-Expose-Headers": "Content-Disposition",
        }
        return Response(
            content=file_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers=headers,
        )
    except Exception as exc:
        _raise_mapped_http(exc)
    return Response(content=b"")


@router.post("/import/parse-preview")
async def parse_import_preview(file: UploadFile = File(...)) -> Dict[str, Any]:
    svc = _get_service()
    try:
        raw_bytes = await file.read()
        return await run_in_threadpool(
            svc.parse_import_bytes,
            file.filename or "import.xlsx",
            raw_bytes,
        )
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/preview/render")
async def render_preview(req: PreviewRenderRequest) -> Dict[str, Any]:
    svc = _get_service()
    try:
        return await run_in_threadpool(
            svc.render_preview,
            template_id=req.template_id,
            left_data=req.left_data,
            right_data=req.right_data,
            custom_elements=req.custom_elements,
            spec=req.spec,
        )
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/print/direct")
async def print_direct(
    req: DirectPrintRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    svc = _get_service()
    try:
        res = await run_in_threadpool(
            svc.print_direct,
            printer_name=req.printer_name,
            template_id=req.template_id,
            mode=req.mode,
            items=req.items,
            elements=req.elements,
            spec=req.spec,
            preservation_batch_id=req.preservation_batch_id,
        )
        if res.get("preservation_batch_marked"):
            await broadcaster.broadcast(
                "data_updated",
                {"module": "biobank_preservation"},
                exclude_id=x_client_id,
            )
        return res
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/print/batch-records")
async def print_batch_records(
    req: BatchRecordsPrintRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    svc = _get_service()
    try:
        res = await run_in_threadpool(
            svc.print_batch_records,
            printer_name=req.printer_name,
            template_id=req.template_id,
            records=req.records,
            copies=req.copies,
            repeat_mode=req.repeat_mode,
            mode=req.mode,
            elements=req.elements,
            spec=req.spec,
            preservation_batch_id=req.preservation_batch_id,
        )
        if res.get("preservation_batch_marked"):
            await broadcaster.broadcast(
                "data_updated",
                {"module": "biobank_preservation"},
                exclude_id=x_client_id,
            )
        return res
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/print/batch-sequence")
async def print_batch_sequence(req: BatchSequenceRequest) -> Dict[str, Any]:
    svc = _get_service()
    try:
        return await run_in_threadpool(
            svc.print_batch_sequence,
            printer_name=req.printer_name,
            template_id=req.template_id,
            prefix=req.prefix,
            start_num=req.start_num,
            count=req.count,
            step=req.step,
            digits=req.digits,
            suffix=req.suffix,
            extra_fields=req.extra_fields,
            mode=req.mode,
            elements=req.elements,
            spec=req.spec,
        )
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.get("/from-preservation-batch/{batch_id}")
async def build_from_preservation_batch(
    batch_id: str,
    expand_tubes: bool = Query(True),
) -> Dict[str, Any]:
    svc = _get_service()
    try:
        return await run_in_threadpool(
            svc.build_records_from_preservation_batch,
            batch_id,
            expand_tubes=expand_tubes,
        )
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/from-strains")
async def build_from_strains(req: StrainRecordsBuildRequest) -> Dict[str, Any]:
    svc = _get_service()
    try:
        return await run_in_threadpool(
            svc.build_records_from_strain_ids,
            req.record_ids,
            expand_tubes=req.expand_tubes,
        )
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/resolve-latin-names")
async def resolve_latin_names(req: ResolveLatinNamesRequest) -> Dict[str, Any]:
    svc = _get_service()
    try:
        mapping = await run_in_threadpool(svc.resolve_latin_names, req.names)
        return {"status": "success", "mapping": mapping}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}
