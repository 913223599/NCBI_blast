
import logging
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from typing import Any, Dict, List, Optional
from ...core.broadcaster import broadcaster

logger = logging.getLogger("api_server")
router = APIRouter(tags=["Settings"])

# ─── 模型定义 ─────────────────────────────────────────

class ApiKeyRequest(BaseModel):
    key: str

class ModelRequest(BaseModel):
    model_key: str

class AddModelRequest(BaseModel):
    key: str
    name: str

class LanShareRequest(BaseModel):
    enabled: bool

# ─── API Key 管理 ─────────────────────────────────────

@router.get("/api/settings/api_key/{service}")
async def get_api_key(service: str):
    from ...utils.config_manager import get_config_manager
    return {"key": get_config_manager().get_api_key(service)}

@router.post("/api/settings/api_key/{service}")
async def save_api_key(service: str, req: ApiKeyRequest):
    from ...utils.config_manager import get_config_manager
    try:
        get_config_manager().set_api_key(service, req.key)
        await broadcaster.broadcast("data_updated", {"module": "config"})
        return {"success": True}
    except Exception as exc:
        logger.warning("保存 API Key 失败 (%s): %s", service, exc)
        return {"success": False, "error": str(exc)}

# ─── AI 模型配置 ──────────────────────────────────────

@router.get("/api/settings/ai_model")
async def get_ai_model():
    from ...utils.config_manager import get_config_manager
    settings = get_config_manager().get_advanced_settings()
    return {"model": settings.get("ai_model", "deepseek-r1")}

@router.post("/api/settings/ai_model")
async def save_ai_model(req: ModelRequest):
    from ...utils.config_manager import get_config_manager
    try:
        config = get_config_manager()
        config.set_advanced_settings({'ai_model': req.model_key})
        # 清除全局翻译器缓存以强制应用新模型
        import src.utils.translation.biology_translator as bt
        bt._global_translator = None
        await broadcaster.broadcast("data_updated", {"module": "config"})
        return {"success": True}
    except Exception as exc:
        logger.warning("保存 AI 模型配置失败: %s", exc)
        return {"success": False, "error": str(exc)}

@router.get("/api/settings/ai_models")
async def get_ai_models():
    from ...utils.config_manager import get_config_manager
    models = get_config_manager().get_supported_models()
    if isinstance(models, dict):
        return [{"key": k, "name": v} for k, v in models.items()]
    return models

@router.post("/api/settings/ai_models")
async def add_ai_model(req: AddModelRequest):
    from ...utils.config_manager import get_config_manager
    try:
        get_config_manager().add_supported_model(req.key, req.name)
        await broadcaster.broadcast("data_updated", {"module": "config"})
        return {"success": True}
    except Exception as exc:
        logger.warning("新增 AI 模型配置失败 (%s): %s", req.key, exc)
        return {"success": False, "error": str(exc)}

@router.delete("/api/settings/ai_models/{key}")
async def delete_ai_model(key: str):
    from ...utils.config_manager import get_config_manager
    try:
        get_config_manager().remove_supported_model(key)
        await broadcaster.broadcast("data_updated", {"module": "config"})
        return {"success": True}
    except Exception as exc:
        logger.warning("删除 AI 模型配置失败 (%s): %s", key, exc)
        return {"success": False, "error": str(exc)}

# ─── UI 与语言 ────────────────────────────────────────

@router.get("/api/settings/ui_language")
async def get_ui_language():
    from ...utils.ui_translation_manager import get_ui_translator
    return {"language": get_ui_translator().get_language()}

@router.get("/api/settings/ui_translations")
async def get_ui_translations(lang: Optional[str] = None, reload: bool = False):
    from ...utils.ui_translation_manager import get_ui_translator
    translator = get_ui_translator()
    locales_path = getattr(translator, "locales_path", "")
    target_lang = lang if lang in ("zh_CN", "en_US") else translator.get_language()
    logger.debug(f"UI 翻译请求: 语种={target_lang}, 路径={locales_path}")
    if reload or not getattr(translator, "translations", None):
        translator.load_all_translations()
    if hasattr(translator, "translations") and isinstance(translator.translations, dict) and target_lang in translator.translations:
        return translator.translations.get(target_lang, {})
    return translator.get_all_translations_for_current_lang()

# ─── 局域网共享模式 ────────────────────────────────────

@router.get("/api/settings/lan_share")
async def get_lan_share():
    from ...utils.config_manager import get_config_manager
    return {"enabled": get_config_manager().get_config_value("lan_share", False)}

@router.get("/api/settings/lan_info")
async def get_lan_info():
    """获取本机局域网共享的详细连接信息"""
    from ...utils.config_manager import get_config_manager
    from ..lan_share import LanShareManager
    
    ips = LanShareManager.get_local_ips()
    primary_ip = ips[0] if ips else "127.0.0.1"
    
    return {
        "enabled": get_config_manager().get_config_value("lan_share", False),
        "ip": primary_ip,
        "all_ips": ips,
        "port": 8765
    }

@router.post("/api/settings/lan_share")
async def save_lan_share(req: LanShareRequest):
    from ...utils.config_manager import get_config_manager
    try:
        get_config_manager().set_config_value("lan_share", req.enabled)
        await broadcaster.broadcast("data_updated", {"module": "network"})
        return {"success": True}
    except Exception as exc:
        logger.warning("保存局域网共享开关失败: %s", exc)
        return {"success": False, "error": str(exc)}

# ─── 软件更新管理 ────────────────────────────────────

class PullUpdateRequest(BaseModel):
    auto_stash: bool = True
    resolve_conflicts: bool = False


class SpadesUpgradeRequest(BaseModel):
    target_version: Optional[str] = None
    wait: bool = False


@router.get("/api/settings/update/status")
async def get_update_status():
    """获取本地 Git 版本与分支状态"""
    from starlette.concurrency import run_in_threadpool
    from ..utils.git_updater import get_git_info
    return await run_in_threadpool(get_git_info)


@router.get("/api/settings/update/workspace-details")
async def get_update_workspace_details(max_items: int = 200):
    """只读获取本地 Git 工作区未提交改动、未合并冲突及 stash 明细"""
    from starlette.concurrency import run_in_threadpool
    from ..utils.git_updater import get_git_workspace_details
    safe_limit = max(1, min(1000, int(max_items)))
    return await run_in_threadpool(get_git_workspace_details, max_items=safe_limit)

@router.get("/api/settings/update/check")
async def check_update():
    """从 GitHub 远程仓库检查更新"""
    from starlette.concurrency import run_in_threadpool
    from ..utils.git_updater import check_remote_update
    return await run_in_threadpool(check_remote_update)

@router.post("/api/settings/update/pull")
async def pull_update(req: PullUpdateRequest):
    """从 GitHub 拉取更新并合并到本地分支"""
    from starlette.concurrency import run_in_threadpool
    from ..utils.git_updater import pull_remote_update
    return await run_in_threadpool(
        pull_remote_update,
        auto_stash=req.auto_stash,
        resolve_conflicts=req.resolve_conflicts,
    )


@router.get("/api/settings/update/spades/status")
async def get_spades_update_status(probe: bool = True):
    """获取本地/托管 SPAdes 拼接引擎安装状态与版本信息"""
    from starlette.concurrency import run_in_threadpool
    from ...assembly.spades.manager import get_spades_manager

    return await run_in_threadpool(get_spades_manager().get_status, probe_version=probe)


@router.get("/api/settings/update/spades/check")
async def check_spades_update():
    """检查 GitHub ablab/spades 最新正式发行版并与本机版本比对"""
    from starlette.concurrency import run_in_threadpool
    from ...assembly.spades.manager import get_spades_manager

    return await run_in_threadpool(get_spades_manager().check_latest_release)


@router.post("/api/settings/update/spades/upgrade")
async def upgrade_spades(req: Optional[SpadesUpgradeRequest] = None):
    """下载并原子升级项目托管的 SPAdes 运行时（默认异步后台执行并返回进度快照）"""
    from starlette.concurrency import run_in_threadpool
    from ...assembly.spades.manager import get_spades_manager

    params = req or SpadesUpgradeRequest()
    mgr = get_spades_manager()
    if params.wait:
        return await run_in_threadpool(mgr.install_or_upgrade, target_version=params.target_version)
    return mgr.start_upgrade_async(target_version=params.target_version)


@router.get("/api/settings/update/spades/progress")
async def get_spades_upgrade_progress():
    """查询 SPAdes 后台安装/升级任务的实时进度与日志"""
    from ...assembly.spades.manager import get_spades_manager

    mgr = get_spades_manager()
    return {
        "progress": mgr.get_upgrade_progress(),
        "current_info": mgr.get_status(probe_version=False, use_cache=True),
    }


# ─── 无头浏览器环境检查与自修复 ─────────────────────────

class BrowserEnvUpdateRequest(BaseModel):
    enabled: Optional[bool] = None
    headless: Optional[bool] = None
    auto_install: bool = True
    use_system_browser_fallback: Optional[bool] = None
    executable_path: Optional[str] = None
    browsers_path: Optional[str] = None
    probe_launch: bool = True


@router.get("/api/settings/browser_env")
async def get_settings_browser_env(probe: bool = False):
    """检查无头浏览器配置、Playwright 内核与可用状态"""
    from starlette.concurrency import run_in_threadpool
    from ...utils.headless_browser_manager import inspect_headless_browser

    return await run_in_threadpool(inspect_headless_browser, None, None, probe)


@router.post("/api/settings/browser_env/repair")
async def repair_settings_browser_env(req: Optional[BrowserEnvUpdateRequest] = None):
    """按需更新无头浏览器配置并触发自检自修复"""
    from starlette.concurrency import run_in_threadpool
    from ...utils.headless_browser_manager import repair_headless_browser

    params = req or BrowserEnvUpdateRequest()
    patch_cfg: Dict[str, object] = {}
    if params.enabled is not None:
        patch_cfg["enabled"] = params.enabled
    if params.headless is not None:
        patch_cfg["headless"] = params.headless
    if params.use_system_browser_fallback is not None:
        patch_cfg["use_system_browser_fallback"] = params.use_system_browser_fallback
    if params.executable_path is not None:
        patch_cfg["executable_path"] = params.executable_path
    if params.browsers_path is not None:
        patch_cfg["browsers_path"] = params.browsers_path

    return await run_in_threadpool(
        repair_headless_browser,
        None,
        None,
        auto_install=params.auto_install,
        probe_launch=params.probe_launch,
        patch_config=patch_cfg or None,
    )


# ─── 云端数据库配置与只读连通性测试 ──────────────────────────

class CloudDbSaveRequest(BaseModel):
    enabled: Optional[bool] = None
    provider: Optional[str] = None
    host: Optional[str] = None
    port: Optional[int] = None
    database: Optional[str] = None
    username: Optional[str] = None
    password: Optional[str] = None
    clear_password: bool = False
    ssl_mode: Optional[str] = None
    ssl_ca_path: Optional[str] = None
    connect_timeout_sec: Optional[int] = None
    read_timeout_sec: Optional[int] = None
    write_timeout_sec: Optional[int] = None
    pool_size: Optional[int] = None
    max_overflow: Optional[int] = None
    pool_recycle_sec: Optional[int] = None
    pool_pre_ping: Optional[bool] = None
    retry_count: Optional[int] = None
    note: Optional[str] = None


class CloudDbTestRequest(CloudDbSaveRequest):
    pass


@router.get("/api/settings/cloud_databases")
async def get_cloud_databases():
    """读取全部云端数据库配置槽位（敏感密码严格脱敏）。"""
    from starlette.concurrency import run_in_threadpool
    from ..services import cloud_db_config_service as cloud_mod

    return await run_in_threadpool(cloud_mod.get_cloud_db_config_service().list_profiles)


@router.post("/api/settings/cloud_databases/{profile_id}")
async def save_cloud_database(profile_id: str, req: CloudDbSaveRequest):
    """保存指定槽位的云端数据库配置及隔离密码。"""
    from starlette.concurrency import run_in_threadpool
    from ..services import cloud_db_config_service as cloud_mod

    payload = req.model_dump(exclude_unset=True)
    try:
        res = await run_in_threadpool(
            cloud_mod.get_cloud_db_config_service().save_profile,
            profile_id,
            payload,
        )
        await broadcaster.broadcast("data_updated", {"module": "cloud_db_config"})
        return res
    except Exception as exc:
        logger.warning("保存云端数据库配置失败 (profile=%s): %s", profile_id, exc)
        return {"success": False, "error": str(exc)}


@router.post("/api/settings/cloud_databases/{profile_id}/test")
async def test_cloud_database(profile_id: str, req: Optional[CloudDbTestRequest] = None):
    """使用当前草稿或已存配置执行只读连通性测试。"""
    from starlette.concurrency import run_in_threadpool
    from ..services import cloud_db_config_service as cloud_mod

    payload = req.model_dump(exclude_unset=True) if req is not None else None
    try:
        return await run_in_threadpool(
            cloud_mod.get_cloud_db_config_service().test_connection,
            profile_id,
            payload,
        )
    except Exception as exc:
        logger.warning("测试云端数据库连接失败 (profile=%s): %s", profile_id, exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.delete("/api/settings/cloud_databases/{profile_id}/secret")
async def delete_cloud_database_secret(profile_id: str):
    """清空指定云端数据库槽位已保存的密码。"""
    from starlette.concurrency import run_in_threadpool
    from ..services import cloud_db_config_service as cloud_mod

    try:
        res = await run_in_threadpool(
            cloud_mod.get_cloud_db_config_service().clear_password,
            profile_id,
        )
        await broadcaster.broadcast("data_updated", {"module": "cloud_db_config"})
        return res
    except Exception as exc:
        logger.warning("清除云端数据库密码失败 (profile=%s): %s", profile_id, exc)
        return {"success": False, "error": str(exc)}


# ─── 云端数据库表结构检查、幂等迁移与双库巡检 (Phase 1) ──────────


class CloudDbMigrateRequest(BaseModel):
    dry_run: bool = False
    run_explain_checks: bool = True


class CloudDbAuditRequest(BaseModel):
    bacterial_db: str = "biobank_bacterial"
    viral_db: str = "biobank_viral"


@router.get("/api/settings/cloud_databases/{profile_id}/schema")
async def inspect_cloud_database_schema(profile_id: str):
    """检查指定云端数据库槽位的业务表结构与迁移版本状态。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import migrator as cloud_migrator

    try:
        return await run_in_threadpool(cloud_migrator.inspect_schema, profile_id)
    except Exception as exc:
        logger.warning("检查云端数据库表结构失败 (profile=%s): %s", profile_id, exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/settings/cloud_databases/{profile_id}/migrate")
async def migrate_cloud_database_schema(
    profile_id: str,
    req: Optional[CloudDbMigrateRequest] = None,
):
    """执行云端数据库幂等建表迁移（支持 Dry-Run 预览与 EXPLAIN 探查）。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import migrator as cloud_migrator

    params = req or CloudDbMigrateRequest()
    try:
        res = await run_in_threadpool(
            cloud_migrator.apply_migrations,
            profile_id,
            dry_run=params.dry_run,
            run_explain_checks=params.run_explain_checks,
        )
        if not params.dry_run and isinstance(res, dict) and res.get("success") and res.get("ok"):
            await broadcaster.broadcast("data_updated", {"module": "cloud_db_schema"})
        return res
    except Exception as exc:
        logger.warning("执行云端数据库迁移失败 (profile=%s): %s", profile_id, exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/settings/cloud_databases/{profile_id}/audit")
async def audit_cloud_database_consistency(
    profile_id: str,
    req: Optional[CloudDbAuditRequest] = None,
):
    """执行细菌与病毒云库之间的跨库只读一致性巡检。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import backup_and_audit as cloud_audit

    params = req or CloudDbAuditRequest()
    try:
        return await run_in_threadpool(
            cloud_audit.run_consistency_audit,
            profile_id,
            bacterial_db=params.bacterial_db,
            viral_db=params.viral_db,
        )
    except Exception as exc:
        logger.warning("执行云端数据库跨库巡检失败 (profile=%s): %s", profile_id, exc)
        return {"success": False, "ok": False, "error": str(exc)}


# ─── 云端数据库同步开关、Outbox 状态与本地->云单向推送 (Phase 2A) ────


class CloudDbSyncToggleRequest(BaseModel):
    enabled: bool


class CloudDbPushRequest(BaseModel):
    dry_run: bool = True
    bootstrap_snapshot: bool = False
    batch_size: int = 100


@router.get("/api/settings/cloud_databases/sync/status")
async def get_cloud_db_sync_status():
    """查询全局云端同步开关状态、设备 ID、Outbox 计数与未解决冲突列表。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import outbox_store

    try:
        return await run_in_threadpool(outbox_store.get_sync_status)
    except Exception as exc:
        logger.warning("获取云端数据库同步状态失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/settings/cloud_databases/sync/toggle")
async def toggle_cloud_db_sync(req: CloudDbSyncToggleRequest):
    """切换云端数据库全局同步总开关。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import outbox_store

    try:
        res = await run_in_threadpool(outbox_store.set_sync_enabled, req.enabled)
        if isinstance(res, dict) and res.get("success") and res.get("ok", True):
            await broadcaster.broadcast("data_updated", {"module": "cloud_db_sync"})
        return res
    except Exception as exc:
        logger.warning("切换云端数据库同步开关失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/settings/cloud_databases/{profile_id}/push")
async def push_cloud_db_outbox(
    profile_id: str,
    req: Optional[CloudDbPushRequest] = None,
):
    """执行本地 Outbox 向指定云端数据库的单向灰度推送或影子预演。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import push_engine

    params = req or CloudDbPushRequest()

    def _emit_push_progress(payload: Dict[str, object]) -> None:
        broadcaster.broadcast_sync("cloud_db_push_progress", payload)

    try:
        res = await run_in_threadpool(
            push_engine.push_outbox_to_cloud,
            profile_id,
            dry_run=params.dry_run,
            bootstrap_snapshot=params.bootstrap_snapshot,
            batch_size=params.batch_size,
            progress_callback=_emit_push_progress,
        )
        if (
            not params.dry_run
            and isinstance(res, dict)
            and res.get("success")
            and res.get("ok", True)
        ):
            await broadcaster.broadcast("data_updated", {"module": "cloud_db_sync"})
        return res
    except Exception as exc:
        logger.warning("执行云端数据库推送失败 (profile=%s): %s", profile_id, exc)
        return {"success": False, "ok": False, "error": str(exc)}


# ─── 云端数据库云->本地只读游标拉取 (Phase 2B) ──────────────────


class CloudDbPullRequest(BaseModel):
    target_mode: str = "shadow"
    page_size: int = 200
    reset_cursors: bool = False


@router.get("/api/settings/cloud_databases/pull/status")
async def get_cloud_db_pull_status():
    """查询云端数据库拉取游标与最近一次拉取摘要。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import outbox_store

    try:
        return await run_in_threadpool(outbox_store.get_pull_status)
    except Exception as exc:
        logger.warning("获取云端数据库拉取状态失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/settings/cloud_databases/{profile_id}/pull")
async def pull_cloud_db_to_local(
    profile_id: str,
    req: Optional[CloudDbPullRequest] = None,
):
    """执行云端->本地对比拉取（shadow 走三级索引差异对比；production 走增量游标落盘）。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import hash_diff_engine, pull_engine

    params = req or CloudDbPullRequest()

    def _emit_pull_progress(payload: Dict[str, object]) -> None:
        broadcaster.broadcast_sync("cloud_db_pull_progress", payload)

    try:
        if params.target_mode == "shadow":
            return await run_in_threadpool(
                hash_diff_engine.compare_cloud_with_local_by_hash,
                profile_id,
                progress_callback=_emit_pull_progress,
            )

        res = await run_in_threadpool(
            pull_engine.pull_cloud_to_local,
            profile_id,
            target_mode=params.target_mode,
            page_size=params.page_size,
            reset_cursors=params.reset_cursors,
            progress_callback=_emit_pull_progress,
        )
        if (
            params.target_mode == "production"
            and isinstance(res, dict)
            and res.get("success")
            and res.get("ok", True)
        ):
            from .strains import invalidate_cache as invalidate_strain_cache

            invalidate_strain_cache()
            await broadcaster.broadcast("data_updated", {"module": "cloud_db_sync"})
            await broadcaster.broadcast("data_updated", {"module": "strains"})
            await broadcaster.broadcast("data_updated", {"module": "biobank_matching"})
        return res
    except Exception as exc:
        logger.warning("执行云端数据库拉取失败 (profile=%s): %s", profile_id, exc)
        return {"success": False, "ok": False, "error": str(exc)}


# ─── Phase 2C & Phase 3 策略、调度、对账、冲突处置与腾讯对账路由 ─────


class CloudDbSyncPolicyRequest(BaseModel):
    operator_name: Optional[str] = None
    read_only_mode: Optional[bool] = None
    policy: Optional[Dict[str, Any]] = None


class CloudDbSchedulerControlRequest(BaseModel):
    action: str
    direction: str = "both"
    profiles: List[str] = ["bacterial", "viral"]


class CloudDbReconcileRequest(BaseModel):
    target_mode: str = "shadow"
    auto_heal: bool = True


class CloudDbConflictResolveRequest(BaseModel):
    resolution: str
    resolution_note: str = ""
    target_mode: str = "production"


class CloudDbAllocationProbeRequest(BaseModel):
    genus_code: str
    box_ids: List[str] = []


class CloudDbPromoteTempRequest(BaseModel):
    mappings: List[Dict[str, str]]


class CloudDbTencentReconcileRequest(BaseModel):
    sheet_rows: List[Dict[str, Any]]
    db_samples: List[Dict[str, Any]]
    header_aliases: Optional[Dict[str, str]] = None
    compare_fields: List[str] = ["species", "original_code", "box_id", "position"]


class CloudDbTencentWritebackRequest(BaseModel):
    planned_writes: List[Dict[str, Any]]
    current_sheet_rows: List[Dict[str, Any]]
    header_aliases: Optional[Dict[str, str]] = None


class CloudDbTencentMatrixRequest(BaseModel):
    assays: List[Dict[str, Any]]


@router.get("/api/settings/cloud_databases/sync/policy")
async def get_cloud_db_sync_policy():
    """获取同步策略、只读开关、操作员标识、最近对账摘要与调度器运行态。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import outbox_store, sync_scheduler

    def _collect() -> Dict[str, Any]:
        status = outbox_store.get_reconcile_status()
        status["scheduler"] = sync_scheduler.get_cloud_db_sync_scheduler().get_runtime_status()
        return status

    try:
        return await run_in_threadpool(_collect)
    except Exception as exc:
        logger.warning("获取云端数据库同步策略失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/settings/cloud_databases/sync/policy")
async def update_cloud_db_sync_policy(req: CloudDbSyncPolicyRequest):
    """更新操作员名称、只读保护模式与自动同步退避策略。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import outbox_store, sync_scheduler

    def _apply() -> Dict[str, Any]:
        if req.operator_name is not None:
            outbox_store.set_operator_name(req.operator_name)
        if req.read_only_mode is not None:
            outbox_store.set_read_only_mode(req.read_only_mode)
        if req.policy is not None:
            outbox_store.set_auto_sync_policy(req.policy)
        status = outbox_store.get_reconcile_status()
        status["scheduler"] = sync_scheduler.get_cloud_db_sync_scheduler().get_runtime_status()
        return status

    try:
        res = await run_in_threadpool(_apply)
        await broadcaster.broadcast("data_updated", {"module": "cloud_db_sync"})
        return res
    except Exception as exc:
        logger.warning("更新云端数据库同步策略失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.get("/api/settings/cloud_databases/sync/scheduler/status")
async def get_cloud_db_scheduler_status():
    """查询后台云同步调度器实时运行态。"""
    from ..services.cloud_db import sync_scheduler

    try:
        res = sync_scheduler.get_cloud_db_sync_scheduler().get_runtime_status()
        res.setdefault("success", True)
        res.setdefault("ok", True)
        return res
    except Exception as exc:
        logger.warning("查询云端同步调度器状态失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/settings/cloud_databases/sync/scheduler/control")
async def control_cloud_db_scheduler(req: CloudDbSchedulerControlRequest):
    """控制后台同步调度器（pause / resume / trigger_now）。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import sync_scheduler

    action = str(req.action or "").strip().lower()
    sched = sync_scheduler.get_cloud_db_sync_scheduler()
    try:
        if action == "pause":
            sched.pause()
            return {"success": True, "ok": True, "action": action, "scheduler": sched.get_runtime_status()}
        if action == "resume":
            sched.resume()
            return {"success": True, "ok": True, "action": action, "scheduler": sched.get_runtime_status()}
        if action == "trigger_now":
            return await run_in_threadpool(
                sched.trigger_now,
                direction=req.direction,
                profiles=tuple(req.profiles) if req.profiles else ("bacterial", "viral"),
            )
        return {"success": False, "ok": False, "error": f"不支持的调度动作: {req.action}"}
    except Exception as exc:
        logger.warning("控制云端同步调度器失败 (action=%s): %s", action, exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/settings/cloud_databases/tencent/reconcile")
async def reconcile_tencent_sheet(req: CloudDbTencentReconcileRequest):
    """基于稳定记录身份对腾讯文档行与云/本地样本执行只读对账。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import tencent_reconciler

    try:
        return await run_in_threadpool(
            tencent_reconciler.reconcile_sheet_rows_with_db,
            req.sheet_rows,
            req.db_samples,
            header_aliases=req.header_aliases,
            compare_fields=tuple(req.compare_fields),
        )
    except Exception as exc:
        logger.warning("腾讯文档对账执行失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/settings/cloud_databases/tencent/validate_writeback")
async def validate_tencent_writeback(req: CloudDbTencentWritebackRequest):
    """受控回写前置漂移校验门禁。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import tencent_reconciler

    try:
        return await run_in_threadpool(
            tencent_reconciler.validate_writeback_plan,
            req.planned_writes,
            req.current_sheet_rows,
            header_aliases=req.header_aliases,
        )
    except Exception as exc:
        logger.warning("腾讯文档回写校验失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/settings/cloud_databases/tencent/matrix")
async def aggregate_tencent_phage_matrix(req: CloudDbTencentMatrixRequest):
    """实时从配型明细聚合噬菌体-宿主裂解双向矩阵。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import tencent_reconciler

    try:
        return await run_in_threadpool(
            tencent_reconciler.aggregate_phage_host_matrix,
            req.assays,
        )
    except Exception as exc:
        logger.warning("聚合噬菌体-宿主裂解矩阵失败: %s", exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/settings/cloud_databases/{profile_id}/reconcile")
async def reconcile_cloud_db_hashes(
    profile_id: str,
    req: Optional[CloudDbReconcileRequest] = None,
):
    """执行全量摘要与轻量版本号对账，并在开启 auto_heal 时定点补拉自愈。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import reconciler

    params = req or CloudDbReconcileRequest()
    try:
        return await run_in_threadpool(
            reconciler.run_hash_reconciliation,
            profile_id,
            target_mode=params.target_mode,
            auto_heal=params.auto_heal,
        )
    except Exception as exc:
        logger.warning("执行云端哈希对账失败 (profile=%s): %s", profile_id, exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/settings/cloud_databases/conflicts/{conflict_id}/resolve")
async def resolve_cloud_db_conflict(
    conflict_id: str,
    req: CloudDbConflictResolveRequest,
):
    """人工处置冲突（adopt_cloud / force_local / dismiss）。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import conflict_resolver

    try:
        res = await run_in_threadpool(
            conflict_resolver.resolve_conflict,
            conflict_id,
            resolution=req.resolution,
            resolution_note=req.resolution_note,
            target_mode=req.target_mode,
        )
        if isinstance(res, dict) and res.get("success") and res.get("ok", True):
            await broadcaster.broadcast("data_updated", {"module": "cloud_db_sync"})
        return res
    except Exception as exc:
        logger.warning("处置云端同步冲突失败 (conflict=%s): %s", conflict_id, exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.get("/api/settings/cloud_databases/{profile_id}/preflight_merge")
async def preflight_cloud_db_merge(profile_id: str):
    """首次切换生产合库前只读预检重号与存量差异。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import conflict_resolver

    try:
        return await run_in_threadpool(conflict_resolver.preflight_production_merge, profile_id)
    except Exception as exc:
        logger.warning("执行合库预检失败 (profile=%s): %s", profile_id, exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/settings/cloud_databases/{profile_id}/allocation/probe")
async def probe_cloud_db_allocation(
    profile_id: str,
    req: CloudDbAllocationProbeRequest,
):
    """只读探测云端该属已占流水号与目标冻存盒占用孔位（断网优雅降级）。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import allocation_guard

    try:
        return await run_in_threadpool(
            allocation_guard.probe_cloud_occupied_codes_and_slots,
            profile_id,
            req.genus_code,
            box_ids=req.box_ids,
        )
    except Exception as exc:
        logger.warning("云端编号与孔位探测失败 (profile=%s): %s", profile_id, exc)
        return {"success": False, "ok": False, "error": str(exc)}


@router.post("/api/settings/cloud_databases/{profile_id}/allocation/promote")
async def promote_cloud_db_temp_codes(
    profile_id: str,
    req: CloudDbPromoteTempRequest,
):
    """将离线 TMP- 临时编号样本原子转正并进入 Outbox 推送队列。"""
    from starlette.concurrency import run_in_threadpool
    from ..services.cloud_db import allocation_guard

    try:
        res = await run_in_threadpool(
            allocation_guard.promote_temp_sample_codes,
            profile_id,
            req.mappings,
        )
        if isinstance(res, dict) and res.get("success") and res.get("ok", True):
            await broadcaster.broadcast("data_updated", {"module": "cloud_db_sync"})
        return res
    except Exception as exc:
        logger.warning("离线临时编号转正失败 (profile=%s): %s", profile_id, exc)
        return {"success": False, "ok": False, "error": str(exc)}

# ─── 前端构建更新（系统设置） ─────────────────────────

@router.get("/api/settings/frontend-build")
async def get_frontend_build_status_api():
    from fastapi.concurrency import run_in_threadpool
    from ..services.frontend_build import get_frontend_build_status

    return await run_in_threadpool(get_frontend_build_status)


@router.post("/api/settings/frontend-build")
async def rebuild_frontend_api(request: Request):
    from fastapi.concurrency import run_in_threadpool
    from ..services.frontend_build import rebuild_frontend

    loopback_hosts = {"127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost"}
    client_host = (request.client.host if request.client else "").strip().lower()
    forwarded_for = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip().lower()
    if client_host not in loopback_hosts or (forwarded_for and forwarded_for not in loopback_hosts):
        raise HTTPException(status_code=403, detail="仅允许在本机触发前端构建")
    return await run_in_threadpool(rebuild_frontend)

@router.get("/api/settings/storage-info")
async def get_storage_info_api():
    from fastapi.concurrency import run_in_threadpool
    from ..services.storage_info import get_local_storage_info

    return await run_in_threadpool(get_local_storage_info)
