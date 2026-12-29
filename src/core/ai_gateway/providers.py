# -*- coding: utf-8 -*-
"""统一 AI 网关多通道 Provider 注册表与 HTTP 适配器（经 http_guard 校验）。"""
from __future__ import annotations

import logging
import os
import re
from typing import Any, Callable, Dict, List, Optional

from ..http_guard import validate_http_url
from .schemas import LEGACY_NAMES, MAX_RESULT_CHARS, WEB_PROVIDERS, normalize_provider

logger = logging.getLogger("core.ai_gateway.providers")

SecretResolverFn = Callable[[str], str]


class ProviderRegistry:
    """管理 mock、多具名 HTTP（OpenAI 兼容）以及 7 大官方网页执行通道。"""

    def __init__(
        self,
        http_providers: Optional[Dict[str, Dict[str, Any]]] = None,
        secret_resolver: Optional[SecretResolverFn] = None,
    ) -> None:
        self._secret_resolver = secret_resolver
        self.http: Dict[str, Dict[str, Any]] = {}
        for name, spec in (http_providers or {}).items():
            self.register_http_provider(name, spec)

    def register_http_provider(self, name: str, spec: Dict[str, Any]) -> None:
        if not re.fullmatch(r"(?:openai|http_[a-z0-9_-]{1,70})", name):
            raise ValueError("HTTP 提供商名称须为 openai 或以 http_ 开头的小写标识符")
        base_url = str(spec.get("base_url") or "").strip().rstrip("/")
        if not base_url:
            raise ValueError(f"提供商 {name} 缺少 base_url")
        validate_http_url(f"{base_url}/chat/completions")

        key_env = spec.get("api_key_env")
        if key_env is not None and (not isinstance(key_env, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key_env)):
            raise ValueError(f"提供商 {name} 的 api_key_env 必须为合法环境变量名或 None")

        model = str(spec.get("model") or "").strip()
        self.http[name] = {
            "base_url": base_url,
            "api_key_env": key_env,
            "model": model,
            "inline_key_id": spec.get("inline_key_id"),
        }

    def _resolve_api_key(self, spec: Dict[str, Any], provider_id: str) -> str:
        key_env = spec.get("api_key_env")
        if key_env:
            val = os.getenv(key_env, "")
            if val:
                return val
        if self._secret_resolver is not None:
            return str(self._secret_resolver(provider_id) or "")
        return ""

    @property
    def local_names(self) -> List[str]:
        return ["mock", *self.http.keys()]

    def is_known(self, provider_id: str) -> bool:
        norm = normalize_provider(provider_id)
        return norm in ("mock", *self.http.keys(), *WEB_PROVIDERS.keys()) or norm.startswith("worker_")

    def describe(self) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = [
            {
                "id": "mock",
                "kind": "mock",
                "configured": True,
                "verified": False,
                "note": "本地模拟通道，不发起外部 AI 调用",
            }
        ]
        for name, spec in self.http.items():
            has_key = not spec.get("api_key_env") or bool(self._resolve_api_key(spec, name))
            items.append(
                {
                    "id": name,
                    "kind": "http",
                    "configured": has_key,
                    "default_model": spec.get("model") or None,
                    "verified": False,
                    "note": "配置就绪不代表远端已联通；任务可覆盖模型名",
                }
            )
        for name, url in WEB_PROVIDERS.items():
            items.append(
                {
                    "id": name,
                    "kind": "browser",
                    "url": url,
                    "configured": None,
                    "verified": False,
                    "note": "支持 Electron 内置协作窗口或 Chrome/Edge 扩展自动执行",
                }
            )
        return items

    async def execute(self, task: Dict[str, Any]) -> str:
        provider = normalize_provider(str(task.get("provider") or ""))
        if provider == "mock":
            return "模拟回复：" + str(task.get("prompt") or "")

        if provider not in self.http:
            raise ValueError(f"不支持本地执行的提供商：{provider}")

        spec = self.http[provider]
        api_key = self._resolve_api_key(spec, provider)
        key_env = spec.get("api_key_env")
        model = str(task.get("model") or spec.get("model") or "").strip()
        if key_env and not api_key:
            raise ValueError(f"缺少服务凭据（环境变量 {key_env} 或系统配置）")
        if not model:
            raise ValueError("请配置默认模型或在任务中指定 model")

        endpoint = f"{spec['base_url']}/chat/completions"
        validate_http_url(endpoint)
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

        import httpx

        async with httpx.AsyncClient(timeout=120.0, follow_redirects=False) as client:
            response = await client.post(
                endpoint,
                headers=headers,
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": str(task.get("prompt") or "")}],
                },
            )
        if response.status_code >= 300:
            logger.warning("AI 网关上游 %s 返回 HTTP %s", provider, response.status_code)
            raise ValueError(f"上游服务返回 HTTP {response.status_code}")

        try:
            content = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise ValueError("上游响应缺少 choices[0].message.content 文本") from exc
        if not isinstance(content, str) or not content.strip():
            raise ValueError("上游未返回非空文本")
        if len(content) > MAX_RESULT_CHARS:
            raise ValueError(f"上游结果超过 {MAX_RESULT_CHARS} 字符限制")
        return content


__all__ = ["LEGACY_NAMES", "WEB_PROVIDERS", "ProviderRegistry", "normalize_provider"]
