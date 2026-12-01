# -*- coding: utf-8 -*-
"""
Biobank 在线文档连接器与插件管理 API 路由（薄路由层）。

严禁导入 `api_server`，严格遵守单向分层依赖。
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from fastapi import APIRouter, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from ...core.broadcaster import broadcaster
from ..services.biobank.connectors.plugin_manager import ConnectorPluginManager
from ..services.biobank.sync_pipeline import BiobankSyncPipeline

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/biobank", tags=["Biobank Connectors & Plugins"])

_plugin_manager_singleton: Optional[ConnectorPluginManager] = None
_sync_pipeline_singleton: Optional[BiobankSyncPipeline] = None


def _get_plugin_manager() -> ConnectorPluginManager:
    global _plugin_manager_singleton
    if _plugin_manager_singleton is None:
        _plugin_manager_singleton = ConnectorPluginManager()
    return _plugin_manager_singleton


def _get_sync_pipeline() -> BiobankSyncPipeline:
    global _sync_pipeline_singleton
    if _sync_pipeline_singleton is None:
        _sync_pipeline_singleton = BiobankSyncPipeline(plugin_manager=_get_plugin_manager())
    return _sync_pipeline_singleton


def _raise_mapped_http(exc: Exception) -> None:
    if isinstance(exc, KeyError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, PermissionError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, (ValueError, FileNotFoundError)):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, NotImplementedError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    logger.exception("Biobank 连接器路由异常: %s", exc)
    raise HTTPException(status_code=500, detail=str(exc)) from exc


class PluginToggleRequest(BaseModel):
    enabled: bool


class RemoteCatalogRequest(BaseModel):
    catalog_url: str


class InstallRemotePluginRequest(BaseModel):
    catalog_url: str
    plugin_id: str


class ConnectorCreateRequest(BaseModel):
    id: Optional[str] = None
    plugin_id: str
    name: str
    enabled: bool = True
    target_type: str = "matching_assays"
    config: Dict[str, Any] = Field(default_factory=dict)
    secrets: Dict[str, Any] = Field(default_factory=dict)
    mapping_profile: Dict[str, Any] = Field(default_factory=dict)


class ConnectorUpdateRequest(BaseModel):
    plugin_id: Optional[str] = None
    name: Optional[str] = None
    enabled: Optional[bool] = None
    target_type: Optional[str] = None
    config: Optional[Dict[str, Any]] = None
    secrets: Optional[Dict[str, Any]] = None
    mapping_profile: Optional[Dict[str, Any]] = None


class OAuthUrlRequest(BaseModel):
    state: Optional[str] = None


class OAuthExchangeRequest(BaseModel):
    code: str


class SyncPreviewRequest(BaseModel):
    connector_id: str
    sheet_id: Optional[str] = None
    target_type: Optional[str] = None
    layout_mode: str = "long_table"
    mapping: Optional[Dict[str, Any]] = None
    conflict_strategy: str = "overwrite_remote"
    panel_id: Optional[str] = None
    raw_text: Optional[str] = None
    limit: int = 200


class SyncCommitRequest(BaseModel):
    connector_id: str
    sheet_id: Optional[str] = None
    target_type: Optional[str] = None
    layout_mode: str = "long_table"
    mapping: Optional[Dict[str, Any]] = None
    conflict_strategy: str = "overwrite_remote"
    panel_id: Optional[str] = None
    raw_text: Optional[str] = None


# ─── 插件市场与生命周期端点 ───────────────────────────────────


@router.get("/plugins")
async def list_plugins() -> Dict[str, Any]:
    mgr = _get_plugin_manager()
    plugins = await run_in_threadpool(mgr.list_plugins)
    return {"plugins": plugins}


@router.post("/plugins/{plugin_id}/toggle")
async def toggle_plugin(plugin_id: str, req: PluginToggleRequest) -> Dict[str, Any]:
    mgr = _get_plugin_manager()
    try:
        plugin = await run_in_threadpool(mgr.toggle_plugin, plugin_id, req.enabled)
        return {"plugin": plugin}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/plugins/install-zip")
async def install_plugin_zip(
    request: Request,
    file: Optional[UploadFile] = File(None),
    zip_path: Optional[str] = Form(None),
) -> Dict[str, Any]:
    mgr = _get_plugin_manager()
    try:
        if file is not None:
            raw_bytes = await file.read()
            plugin = await run_in_threadpool(mgr.install_local_zip, raw_bytes)
            return {"plugin": plugin}

        resolved_path = (zip_path or "").strip()
        if not resolved_path and "application/json" in (request.headers.get("content-type") or ""):
            body = await request.json()
            if isinstance(body, dict):
                resolved_path = str(body.get("zip_path") or "").strip()
        if not resolved_path:
            raise ValueError("必须上传插件 .zip 文件或提供 zip_path")
        plugin = await run_in_threadpool(mgr.install_local_zip, resolved_path)
        return {"plugin": plugin}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/plugins/remote-catalog")
async def fetch_remote_catalog(req: RemoteCatalogRequest) -> Dict[str, Any]:
    mgr = _get_plugin_manager()
    try:
        catalog = await run_in_threadpool(mgr.fetch_remote_catalog, req.catalog_url)
        return {"catalog": catalog}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/plugins/install-remote")
async def install_remote_plugin(req: InstallRemotePluginRequest) -> Dict[str, Any]:
    mgr = _get_plugin_manager()
    try:
        plugin = await run_in_threadpool(mgr.install_remote_plugin, req.catalog_url, req.plugin_id)
        return {"plugin": plugin}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.delete("/plugins/{plugin_id}")
async def uninstall_plugin(plugin_id: str) -> Dict[str, Any]:
    mgr = _get_plugin_manager()
    try:
        removed = await run_in_threadpool(mgr.uninstall_plugin, plugin_id)
        if not removed:
            raise KeyError(f"未找到外部插件: {plugin_id}")
        return {"ok": True, "plugin_id": plugin_id}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/plugins/{plugin_id}/install-deps")
async def install_plugin_deps(plugin_id: str) -> Dict[str, Any]:
    mgr = _get_plugin_manager()
    try:
        return await run_in_threadpool(mgr.install_plugin_dependencies, plugin_id)
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


# ─── 连接器实例配置、OAuth 与表枚举端点 ───────────────────────


@router.get("/connectors")
async def list_connectors() -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    connectors = await run_in_threadpool(pipeline.list_connectors)
    return {"connectors": connectors}


@router.post("/connectors")
async def create_connector(req: ConnectorCreateRequest) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    try:
        connector = await run_in_threadpool(pipeline.create_connector, req.model_dump())
        return {"connector": connector}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.put("/connectors/{connector_id}")
async def update_connector(connector_id: str, req: ConnectorUpdateRequest) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    try:
        payload = req.model_dump(exclude_none=True)
        connector = await run_in_threadpool(pipeline.update_connector, connector_id, payload)
        return {"connector": connector}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.delete("/connectors/{connector_id}")
async def delete_connector(connector_id: str) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    try:
        deleted = await run_in_threadpool(pipeline.delete_connector, connector_id)
        if not deleted:
            raise KeyError(f"连接器不存在: {connector_id}")
        return {"ok": True, "connector_id": connector_id}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/connectors/{connector_id}/test")
async def test_connector(connector_id: str) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    try:
        return await run_in_threadpool(pipeline.test_connector, connector_id)
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/connectors/{connector_id}/oauth/url")
async def build_connector_oauth_url(
    connector_id: str,
    req: Optional[OAuthUrlRequest] = None,
) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    try:
        state = req.state if req is not None else None
        url = await run_in_threadpool(pipeline.build_oauth_url, connector_id, state)
        return {"authorize_url": url}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/connectors/{connector_id}/oauth/exchange")
async def exchange_connector_oauth(connector_id: str, req: OAuthExchangeRequest) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    try:
        return await run_in_threadpool(pipeline.exchange_oauth_code, connector_id, req.code)
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/connectors/{connector_id}/sheets")
async def list_connector_sheets(connector_id: str) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    try:
        sheets = await run_in_threadpool(pipeline.list_connector_sheets, connector_id)
        return {"sheets": sheets}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


# ─── 数据预览、提交同步与快照审计端点 ───────────────────────────


@router.post("/sync/preview")
async def preview_sync(req: SyncPreviewRequest) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    try:
        return await run_in_threadpool(
            pipeline.preview_sync,
            req.connector_id,
            sheet_id=req.sheet_id,
            target_type=req.target_type,
            layout_mode=req.layout_mode,
            mapping=req.mapping,
            conflict_strategy=req.conflict_strategy,
            panel_id=req.panel_id,
            raw_text=req.raw_text,
            limit=req.limit,
        )
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/sync/commit")
async def commit_sync(
    req: SyncCommitRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    try:
        run = await run_in_threadpool(
            pipeline.commit_sync,
            req.connector_id,
            sheet_id=req.sheet_id,
            target_type=req.target_type,
            layout_mode=req.layout_mode,
            mapping=req.mapping,
            conflict_strategy=req.conflict_strategy,
            panel_id=req.panel_id,
            raw_text=req.raw_text,
        )
        from .strains import invalidate_cache

        invalidate_cache()
        await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=x_client_id)
        await broadcaster.broadcast(
            "data_updated", {"module": "biobank_matching"}, exclude_id=x_client_id
        )
        return {"run": run}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.get("/sync/runs")
async def list_sync_runs(
    connector_id: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=500),
) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    runs = await run_in_threadpool(pipeline.list_sync_runs, connector_id, limit)
    return {"runs": runs}


@router.get("/sync/runs/{run_id}/snapshot")
async def get_sync_run_snapshot(run_id: str) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    try:
        snapshot = await run_in_threadpool(pipeline.get_sync_run_snapshot, run_id)
        if snapshot is None:
            raise KeyError(f"同步快照不存在: {run_id}")
        return {"snapshot": snapshot}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}
