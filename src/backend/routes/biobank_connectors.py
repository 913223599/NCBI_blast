# -*- coding: utf-8 -*-
"""
Biobank 在线文档连接器与插件管理 API 路由（薄路由层）。

严禁导入 `api_server`，严格遵守单向分层依赖。
"""
from __future__ import annotations

import html
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field

from ...core.broadcaster import broadcaster
from ..services.biobank.connectors.plugin_manager import ConnectorPluginManager
from ..services.biobank.connectors.tencent_docs_browser import (
    ProfileBusyError,
    TencentDocsBrowserConnector,
)
from ..services.biobank.connectors.url_parser import parse_online_doc_url
from ..services.biobank.matching_sheet_sync import (
    MATCHING_DETAIL_SHEET_NAME,
    MATCHING_MATRIX_SHEET_NAME,
    build_matching_workbook_xlsx_bytes,
    push_matching_to_remote,
)
from ..services.biobank.sync_pipeline import BiobankSyncPipeline
from ..services.biobank.sync_scheduler import BiobankSyncScheduler, get_biobank_sync_scheduler
from ..services.biobank.tencent_docs_sheet_db import RemoteSheetWriteError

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


async def notify_biobank_sync_updated(payload: Dict[str, Any]) -> None:
    """同步写入成功后刷新菌株列表缓存并广播各相关工作台刷新。"""
    from .strains import invalidate_cache

    invalidate_cache()
    exclude_id = payload.get("exclude_client_id")
    target_type = str(payload.get("target_type") or "")
    # 配型测定同步后同时刷新台账页中的「裂解 N / 被裂解 N」计数
    await broadcaster.broadcast("data_updated", {"module": "strains"}, exclude_id=exclude_id)
    if target_type != "strain_records":
        await broadcaster.broadcast("data_updated", {"module": "biobank_matching"}, exclude_id=exclude_id)
    await broadcaster.broadcast("data_updated", {"module": "biobank_connectors"}, exclude_id=exclude_id)


def _get_scheduler() -> BiobankSyncScheduler:
    scheduler = get_biobank_sync_scheduler()
    scheduler.register_on_synced(notify_biobank_sync_updated)
    return scheduler


def _raise_mapped_http(exc: Exception) -> None:
    if isinstance(exc, ProfileBusyError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, KeyError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, PermissionError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, (ValueError, FileNotFoundError)):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, NotImplementedError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, RemoteSheetWriteError):
        logger.warning("远端在线表格写入被拒绝: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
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


class ParseUrlRequest(BaseModel):
    url: str


class BrowserLoginRequest(BaseModel):
    doc_url: Optional[str] = None
    timeout_sec: int = Field(180, ge=15, le=600)


class BrowserLoginSessionRequest(BaseModel):
    doc_url: Optional[str] = None
    wait_timeout_sec: int = Field(180, ge=60, le=600)


class BrowserLoginSessionClickRequest(BaseModel):
    x_ratio: float = Field(..., ge=0.0, le=1.0)
    y_ratio: float = Field(..., ge=0.0, le=1.0)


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
    force_refresh: bool = False


class SyncCommitRequest(BaseModel):
    connector_id: str
    sheet_id: Optional[str] = None
    target_type: Optional[str] = None
    layout_mode: str = "long_table"
    mapping: Optional[Dict[str, Any]] = None
    conflict_strategy: str = "overwrite_remote"
    panel_id: Optional[str] = None
    raw_text: Optional[str] = None
    force_refresh: bool = False
    skip_unchanged_rows: bool = True
    delete_missing_mode: str = "prune_unreferenced"


class ConnectorAutoSyncRequest(BaseModel):
    auto_sync_enabled: bool
    sync_interval_minutes: int = Field(30, ge=5, le=1440)
    auto_sync_sheet_id: Optional[str] = None


class SyncRunsCleanupRequest(BaseModel):
    keep_latest: int = 0
    connector_id: Optional[str] = None


class ConnectorCheckNowRequest(BaseModel):
    sheet_id: Optional[str] = None
    force_refresh: bool = True
    force_sync: bool = False
    conflict_strategy: str = "safe_merge"


class PushMatchingRequest(BaseModel):
    panel_id: Optional[str] = None
    detail_sheet_name: str = MATCHING_DETAIL_SHEET_NAME
    matrix_sheet_name: str = MATCHING_MATRIX_SHEET_NAME
    sync_matrix_sheet: bool = True
    verify_after_write: bool = True
    force_overwrite: bool = False
    split_by_species: bool = True
    export_mode: str = "compact_matrix"
    include_negatives: bool = False


class PushStrainRecordsRequest(BaseModel):
    sample_codes: Optional[List[str]] = None
    force_overwrite: bool = False
    skip_conflicts: bool = False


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
async def list_connector_sheets(
    connector_id: str,
    force_refresh: bool = Query(False),
) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    try:
        sheets = await run_in_threadpool(
            pipeline.list_connector_sheets,
            connector_id,
            force_refresh=force_refresh,
        )
        return {"sheets": sheets}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/connectors/{connector_id}/auto-sync")
async def configure_connector_auto_sync(
    connector_id: str,
    req: ConnectorAutoSyncRequest,
) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    try:
        connector = await run_in_threadpool(
            pipeline.update_auto_sync_config,
            connector_id,
            auto_sync_enabled=req.auto_sync_enabled,
            sync_interval_minutes=req.sync_interval_minutes,
            auto_sync_sheet_id=req.auto_sync_sheet_id,
        )
        await broadcaster.broadcast("data_updated", {"module": "biobank_connectors"})
        return {"connector": connector}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/connectors/{connector_id}/check-now")
async def check_connector_now(
    connector_id: str,
    req: Optional[ConnectorCheckNowRequest] = None,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    scheduler = _get_scheduler()
    try:
        payload = req or ConnectorCheckNowRequest(sheet_id=None, force_refresh=True, force_sync=False)
        res = await scheduler.check_connector_now(
            connector_id,
            force_refresh=payload.force_refresh,
            force_sync=payload.force_sync,
            conflict_strategy=payload.conflict_strategy,
            sheet_id=payload.sheet_id,
            exclude_client_id=x_client_id,
        )
        if not res.get("changed"):
            await broadcaster.broadcast("data_updated", {"module": "biobank_connectors"}, exclude_id=x_client_id)
        return res
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


def _render_oauth_callback_html(
    code: Optional[str],
    state: Optional[str],
    error: Optional[str],
    error_description: Optional[str],
) -> str:
    safe_code = html.escape(code or "")
    safe_state = html.escape(state or "")
    safe_err = html.escape(error or "")
    safe_desc = html.escape(error_description or "")
    if safe_err:
        body = (
            "<h2>授权未完成</h2>"
            f"<p>错误代码：<code>{safe_err}</code></p>"
            f"<p>说明：{safe_desc or '用户取消或权限不足'}</p>"
            "<p>若您没有企业开放平台审批权限，可返回桌面端切换「腾讯文档扫码直连」或「剪贴板粘贴同步」。</p>"
        )
    elif safe_code:
        body = (
            "<h2>OAuth2 授权回调已接收</h2>"
            "<p>请复制下方授权码，返回桌面应用粘贴到授权码输入框完成 Token 交换：</p>"
            f"<pre id='oauth-code' style='padding:12px;background:#f1f5f9;border-radius:6px;user-select:all;'>{safe_code}</pre>"
            f"<p>State 校验标识：<code>{safe_state or '-'}</code></p>"
        )
    else:
        body = (
            "<h2>OAuth2 回调地址就绪</h2>"
            "<p>当前未携带 code 参数，可在开放平台应用回调白名单中填写本地址。</p>"
        )
    return (
        "<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<title>Biobank OAuth2 授权回调</title></head>"
        "<body style='font-family:system-ui,sans-serif;max-width:640px;margin:48px auto;padding:24px;line-height:1.6;color:#1e293b;'>"
        f"{body}"
        "</body></html>"
    )


@router.get("/oauth/callback", response_class=HTMLResponse)
async def oauth_callback(
    code: Optional[str] = Query(None),
    state: Optional[str] = Query(None),
    error: Optional[str] = Query(None),
    error_description: Optional[str] = Query(None),
) -> HTMLResponse:
    content = _render_oauth_callback_html(code, state, error, error_description)
    return HTMLResponse(content=content)


@router.post("/connectors/parse-url")
async def parse_connector_url(req: ParseUrlRequest) -> Dict[str, Any]:
    try:
        parsed = parse_online_doc_url(req.url)
        return {"ok": True, "parsed": parsed}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.get("/connectors/{connector_id}/browser-status")
async def get_connector_browser_status(connector_id: str) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    try:
        conn = await run_in_threadpool(pipeline.get_connector, connector_id)
        browser_conn = TencentDocsBrowserConnector()
        status = await run_in_threadpool(browser_conn.get_login_status, dict(conn.get("config") or {}))
        return {"ok": True, "status": status}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/connectors/{connector_id}/browser-login")
async def trigger_connector_browser_login(
    connector_id: str,
    req: Optional[BrowserLoginRequest] = None,
) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    try:
        conn = await run_in_threadpool(pipeline.get_connector, connector_id)
        cfg = dict(conn.get("config") or {})
        if req is not None and req.doc_url:
            cfg["doc_url"] = req.doc_url
        timeout_sec = req.timeout_sec if req is not None else 180
        browser_conn = TencentDocsBrowserConnector()
        result = await run_in_threadpool(browser_conn.launch_interactive_login, cfg, timeout_sec)
        return result
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/connectors/{connector_id}/login-session")
async def create_browser_login_session(
    connector_id: str,
    req: Optional[BrowserLoginSessionRequest] = None,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """创建远程扫码会话：headless 打开登录页，二维码返回给当前客户端展示。"""
    pipeline = _get_sync_pipeline()
    try:
        conn = await run_in_threadpool(pipeline.get_connector, connector_id)
        cfg = dict(conn.get("config") or {})
        cfg["__connector_id"] = connector_id
        if req is not None and req.doc_url:
            cfg["doc_url"] = req.doc_url
        wait_timeout = req.wait_timeout_sec if req is not None else 180
        browser_conn = TencentDocsBrowserConnector()
        session = await run_in_threadpool(
            browser_conn.start_remote_login,
            cfg,
            client_id=x_client_id or "",
            wait_timeout_sec=wait_timeout,
        )
        return {"ok": True, "session": session}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.get("/connectors/{connector_id}/login-session/{session_id}")
async def get_browser_login_session(
    connector_id: str,
    session_id: str,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    browser_conn = TencentDocsBrowserConnector()
    try:
        session = await run_in_threadpool(
            browser_conn.get_remote_login_session,
            session_id,
            client_id=x_client_id or "",
            connector_id=connector_id,
        )
        return {"ok": True, "session": session}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/connectors/{connector_id}/login-session/{session_id}/click")
async def click_browser_login_session(
    connector_id: str,
    session_id: str,
    req: BrowserLoginSessionClickRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """扫码后的账号/企业选择页：按相对坐标远程点选。"""
    browser_conn = TencentDocsBrowserConnector()
    try:
        session = await run_in_threadpool(
            browser_conn.queue_remote_login_click,
            session_id,
            x_ratio=req.x_ratio,
            y_ratio=req.y_ratio,
            client_id=x_client_id or "",
            connector_id=connector_id,
        )
        return {"ok": True, "session": session}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.delete("/connectors/{connector_id}/login-session/{session_id}")
async def cancel_browser_login_session(
    connector_id: str,
    session_id: str,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    browser_conn = TencentDocsBrowserConnector()
    try:
        session = await run_in_threadpool(
            browser_conn.cancel_remote_login_session,
            session_id,
            client_id=x_client_id or "",
            connector_id=connector_id,
        )
        return {"ok": True, "session": session}
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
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
            force_refresh=req.force_refresh,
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
            force_refresh=req.force_refresh,
            skip_unchanged_rows=req.skip_unchanged_rows,
            delete_missing_mode=req.delete_missing_mode,
        )
        await notify_biobank_sync_updated(
            {"target_type": run.get("target_type"), "exclude_client_id": x_client_id}
        )
        return {"run": run}
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.get("/sync/scheduler/status")
async def get_sync_scheduler_status() -> Dict[str, Any]:
    scheduler = _get_scheduler()
    return await run_in_threadpool(scheduler.get_status)


@router.post("/sync/scheduler/pause")
async def pause_sync_scheduler() -> Dict[str, Any]:
    scheduler = _get_scheduler()
    status = await run_in_threadpool(scheduler.pause)
    await broadcaster.broadcast("data_updated", {"module": "biobank_connectors"})
    return status


@router.post("/sync/scheduler/resume")
async def resume_sync_scheduler() -> Dict[str, Any]:
    scheduler = _get_scheduler()
    status = await run_in_threadpool(scheduler.resume)
    await broadcaster.broadcast("data_updated", {"module": "biobank_connectors"})
    return status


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


@router.post("/sync/runs/cleanup")
async def cleanup_sync_runs(
    req: SyncRunsCleanupRequest,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    try:
        result = await run_in_threadpool(
            pipeline.prune_sync_runs,
            req.keep_latest,
            req.connector_id,
        )
        await broadcaster.broadcast(
            "data_updated",
            {"module": "biobank_connectors"},
            exclude_id=x_client_id,
        )
        return result
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.delete("/sync/runs/{run_id}")
async def delete_sync_run(
    run_id: str,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    pipeline = _get_sync_pipeline()
    try:
        result = await run_in_threadpool(pipeline.delete_sync_run, run_id)
        await broadcaster.broadcast(
            "data_updated",
            {"module": "biobank_connectors"},
            exclude_id=x_client_id,
        )
        return result
    except ValueError as exc:
        if "同步记录不存在" in str(exc):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _raise_mapped_http(exc)
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.get("/matching/online-template/download")
async def download_matching_online_template(
    panel_id: Optional[str] = Query(None),
    include_data: bool = Query(True),
    split_by_species: bool = Query(True),
    export_mode: str = Query("compact_matrix"),
    include_negatives: bool = Query(False),
) -> Response:
    """导出标准化配型在线工作簿 `.xlsx`（默认矩阵主导+紧凑汇总，支持 `archive_full` 全量历史明细归档）。"""
    pipeline = _get_sync_pipeline()
    try:
        xlsx_bytes = await run_in_threadpool(
            build_matching_workbook_xlsx_bytes,
            pipeline.db_path,
            panel_id=panel_id,
            include_existing_data=include_data,
            split_by_species=split_by_species,
            export_mode=export_mode,
            include_negatives=include_negatives,
        )
        suffix = (
            "template"
            if not include_data
            else ("archive_full" if export_mode == "archive_full" else "sync_workbook")
        )
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f'attachment; filename="phage_host_matching_{suffix}.xlsx"'
            },
        )
    except Exception as exc:
        _raise_mapped_http(exc)
    return Response(status_code=500)


@router.post("/connectors/{connector_id}/push-matching")
async def push_matching_to_connector(
    connector_id: str,
    req: Optional[PushMatchingRequest] = None,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """将本地配型测定工作簿（默认矩阵主导+紧凑汇总）推送至远端共享表格。"""
    pipeline = _get_sync_pipeline()
    payload = req or PushMatchingRequest()
    try:
        res = await run_in_threadpool(
            push_matching_to_remote,
            pipeline,
            connector_id,
            panel_id=payload.panel_id,
            detail_sheet_name=payload.detail_sheet_name,
            matrix_sheet_name=payload.matrix_sheet_name,
            sync_matrix_sheet=payload.sync_matrix_sheet,
            verify_after_write=payload.verify_after_write,
            force_overwrite=payload.force_overwrite,
            split_by_species=payload.split_by_species,
            export_mode=payload.export_mode,
            include_negatives=payload.include_negatives,
        )
        if res.get("ok"):
            await notify_biobank_sync_updated(
                {"target_type": "matching_assays", "exclude_client_id": x_client_id}
            )
        return res
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}


@router.post("/connectors/{connector_id}/push-strain-records")
async def push_strain_records_to_connector(
    connector_id: str,
    req: Optional[PushStrainRecordsRequest] = None,
    x_client_id: Optional[str] = Header(None, alias="X-Client-ID"),
) -> Dict[str, Any]:
    """将本地菌株/噬菌体台账字段差量回写到指定在线表格连接器。"""
    from .biobank_preservation import _get_preservation_service

    payload = req.model_dump() if req else {}
    payload["connector_id"] = connector_id
    try:
        svc = _get_preservation_service()
        res = await run_in_threadpool(svc.push_strain_records_to_remote, payload)
        if res.get("ok"):
            await notify_biobank_sync_updated(
                {"target_type": "strain_records", "exclude_client_id": x_client_id}
            )
        return res
    except Exception as exc:
        _raise_mapped_http(exc)
    return {}
