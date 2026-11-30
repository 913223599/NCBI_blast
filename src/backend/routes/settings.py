
import logging
from fastapi import APIRouter
from pydantic import BaseModel
from typing import Optional, Dict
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
        return {"success": False, "error": str(exc)}

@router.delete("/api/settings/ai_models/{key}")
async def delete_ai_model(key: str):
    from ...utils.config_manager import get_config_manager
    try:
        get_config_manager().remove_supported_model(key)
        await broadcaster.broadcast("data_updated", {"module": "config"})
        return {"success": True}
    except Exception as exc:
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
        return {"success": False, "error": str(exc)}

# ─── 软件更新管理 ────────────────────────────────────

class PullUpdateRequest(BaseModel):
    auto_stash: bool = True
    resolve_conflicts: bool = False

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
