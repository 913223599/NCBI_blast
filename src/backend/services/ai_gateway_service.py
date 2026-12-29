# -*- coding: utf-8 -*-
"""平台级统一 AI 网关服务层（单例生命周期、凭据解析与动态扩展打包）。"""
from __future__ import annotations

import hmac
import io
import json
import logging
import os
import secrets
import threading
import zipfile
from pathlib import Path
from typing import Any, Dict, Optional

from src.backend.db_paths import resolve_storage_subdir
from src.core.ai_gateway import (
    GatewayOrchestrator,
    GatewayScheduler,
    GatewayStore,
    InstanceLock,
    ProviderRegistry,
    TaskCreate,
)

logger = logging.getLogger("backend.ai_gateway")
PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _get_gateway_resource_dir() -> Path:
    env_res = (os.environ.get("BIOSTATION_RESOURCES_DIR") or "").strip()
    if env_res:
        candidate = Path(env_res).expanduser().resolve() / "src" / "resources" / "ai_gateway"
        if candidate.is_dir():
            return candidate
    return PROJECT_ROOT / "src" / "resources" / "ai_gateway"


def _read_main_config() -> Dict[str, Any]:
    cfg_path = PROJECT_ROOT / "config.json"
    if not cfg_path.is_file():
        return {}
    try:
        loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("读取 config.json 获取默认 LLM 通道失败: %s", exc)
        return {}


class AiGatewayService:
    """托管统一 AI 网关的 SQLite 存储、多通道注册表、事件调度器与本机配对令牌。"""

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        self.data_dir = Path(data_dir) if data_dir is not None else resolve_storage_subdir("ai_gateway")
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "gateway.sqlite3"
        self.token_path = self.data_dir / "bridge_token.json"
        self.providers_path = self.data_dir / "providers.local.json"
        self._lock = threading.RLock()
        self._instance_lock = InstanceLock(self.db_path)
        self._started = False
        self.token = self._load_or_create_token()
        self.store = GatewayStore(self.db_path)
        self.providers = ProviderRegistry(
            http_providers=self._load_http_providers(),
            secret_resolver=self._resolve_secret,
        )
        self.orchestrator = GatewayOrchestrator(self.store, lambda **kw: TaskCreate(**kw), self.providers)
        self.scheduler = GatewayScheduler(self.store, self.providers, self.orchestrator)

    def _load_or_create_token(self) -> str:
        env_tok = (os.environ.get("AI_GATEWAY_TOKEN") or "").strip()
        if env_tok:
            return env_tok
        if self.token_path.is_file():
            try:
                data = json.loads(self.token_path.read_text(encoding="utf-8"))
                tok = str(data.get("token") or "").strip()
                if tok:
                    return tok
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("读取网关令牌失败，将重新生成: %s", exc)
        tok = secrets.token_urlsafe(32)
        try:
            self.token_path.parent.mkdir(parents=True, exist_ok=True)
            self.token_path.write_text(json.dumps({"token": tok}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except OSError as exc:
            logger.warning("写入网关令牌文件失败: %s", exc)
        return tok

    def _resolve_secret(self, provider_id: str) -> str:
        if provider_id in ("openai", "http_default"):
            cfg = _read_main_config()
            return str(
                cfg.get("llm_api_key")
                or cfg.get("openai_api_key")
                or cfg.get("qwen_api_key")
                or cfg.get("dashscope_api_key")
                or ""
            ).strip()
        return ""

    def _load_http_providers(self) -> Dict[str, Dict[str, Any]]:
        result: Dict[str, Dict[str, Any]] = {}
        main_cfg = _read_main_config()
        default_base = str(main_cfg.get("llm_base_url") or "https://dashscope.aliyuncs.com/compatible-mode/v1").strip()
        default_model = str(main_cfg.get("llm_model") or main_cfg.get("qwen_model") or "").strip()
        result["http_default"] = {
            "base_url": default_base,
            "api_key_env": None,
            "model": default_model,
        }
        if self.providers_path.is_file():
            try:
                raw = json.loads(self.providers_path.read_text(encoding="utf-8"))
                provs = raw.get("providers") if isinstance(raw, dict) else None
                if isinstance(provs, dict):
                    for name, spec in provs.items():
                        if isinstance(spec, dict):
                            result[str(name)] = dict(spec)
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("读取 providers.local.json 失败: %s", exc)
        return result

    def verify_token(self, presented: str) -> bool:
        if not presented:
            return False
        return hmac.compare_digest(self.token, presented.strip())

    def register_http_provider(self, name: str, base_url: str, api_key_env: Optional[str], model: str) -> Dict[str, Any]:
        with self._lock:
            spec = {"base_url": base_url, "api_key_env": api_key_env, "model": model}
            self.providers.register_http_provider(name, spec)
            existing: Dict[str, Any] = {}
            if self.providers_path.is_file():
                try:
                    loaded = json.loads(self.providers_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict) and isinstance(loaded.get("providers"), dict):
                        existing = dict(loaded["providers"])
                except (OSError, json.JSONDecodeError):
                    existing = {}
            existing[name] = spec
            self.providers_path.write_text(
                json.dumps({"providers": existing}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            return {"id": name, "kind": "http", "default_model": model or None, "base_url": base_url}

    async def start(self) -> None:
        with self._lock:
            if self._started:
                return
            try:
                self._instance_lock.acquire()
            except RuntimeError as exc:
                logger.warning("AI 网关实例锁未获取（可能存在多进程测试）: %s", exc)
            self._started = True
        await self.scheduler.start()
        logger.info("平台级统一 AI 网关调度器已启动")

    async def stop(self) -> None:
        await self.scheduler.stop()
        with self._lock:
            self._instance_lock.release()
            self._started = False
        logger.info("平台级统一 AI 网关调度器已关闭")

    def recover_interrupted(self) -> int:
        return self.store.recover()

    def build_extension_zip(self, api_port: int) -> bytes:
        """动态生成绑定当前本地服务端口与配对令牌的统一 AI 网页扩展 ZIP。"""
        ext_dir = _get_gateway_resource_dir() / "browser_extension"
        base_url = f"http://127.0.0.1:{int(api_port)}"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for item in sorted(ext_dir.iterdir()):
                if not item.is_file():
                    continue
                if item.name == "service.js":
                    content = f'// 动态生成：指向当前 Bio-Station 服务端口\nglobalThis.AI_GATEWAY_BASE_URL = "{base_url}";\n'
                elif item.name == "bootstrap.js":
                    payload = json.dumps({"token": self.token})
                    content = f"// 动态生成：本机网关配对令牌\nglobalThis.AI_GATEWAY_BOOTSTRAP = {payload};\n"
                elif item.name == "manifest.json":
                    manifest = json.loads(item.read_text(encoding="utf-8"))
                    manifest["host_permissions"] = [
                        f"{base_url}/*" if str(hp).startswith("http://127.0.0.1:") else hp
                        for hp in manifest.get("host_permissions", [])
                    ]
                    content = json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
                else:
                    content = item.read_text(encoding="utf-8")
                zf.writestr(item.name, content.encode("utf-8"))
        return buf.getvalue()


_SERVICE_INSTANCE: Optional[AiGatewayService] = None
_SERVICE_LOCK = threading.Lock()


def get_ai_gateway_service() -> AiGatewayService:
    global _SERVICE_INSTANCE
    with _SERVICE_LOCK:
        if _SERVICE_INSTANCE is None:
            _SERVICE_INSTANCE = AiGatewayService()
        return _SERVICE_INSTANCE
