# -*- coding: utf-8 -*-
"""公共系统 LLM 配置解析、思考标签清洗与上游错误格式化工具。"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger("core.llm_config")

DEFAULT_LLM_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_LLM_MODEL = "qwen-plus"
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_THINK_TAG_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL | re.IGNORECASE)


def read_main_config(config_path: Optional[Path] = None) -> Dict[str, Any]:
    """读取 Bio-Station 主配置 config.json（缺失或损坏时安全返回空字典）。"""
    candidates = []
    if config_path is not None:
        candidates.append(Path(config_path))
    else:
        candidates.append(_PROJECT_ROOT / "config.json")
        env_data_dir = (os.environ.get("BIOSTATION_DATA_DIR") or "").strip()
        if env_data_dir:
            candidates.append(Path(env_data_dir).expanduser() / "config.json")

    for target in candidates:
        if not target.is_file():
            continue
        try:
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                return loaded
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("读取主配置文件失败 (%s): %s", target, exc)
    return {}


def _resolve_api_key(main_cfg: Dict[str, Any]) -> tuple[str, str]:
    api_keys = main_cfg.get("api_keys")
    if isinstance(api_keys, dict):
        for service in ("dashscope", "openai", "deepseek", "llm"):
            val = str(api_keys.get(service) or "").strip()
            if val:
                return val, f"api_keys.{service}"

    for legacy_key in ("llm_api_key", "openai_api_key", "qwen_api_key", "dashscope_api_key"):
        val = str(main_cfg.get(legacy_key) or "").strip()
        if val:
            return val, legacy_key

    for env_name in ("DASHSCOPE_API_KEY", "OPENAI_API_KEY", "LLM_API_KEY"):
        val = str(os.environ.get(env_name) or "").strip()
        if val:
            return val, f"env.{env_name}"

    return "", ""


def _resolve_model(
    main_cfg: Dict[str, Any],
    extra_cfg: Dict[str, Any],
    model_override: str,
) -> tuple[str, str]:
    clean_override = model_override.strip()
    if clean_override:
        return clean_override, "override"

    extra_model = str(extra_cfg.get("llm_model") or "").strip()
    if extra_model:
        return extra_model, "report_config.llm_model"

    adv = main_cfg.get("advanced_settings")
    if isinstance(adv, dict):
        for key in ("ai_model", "ai_translation_model"):
            val = str(adv.get(key) or "").strip()
            if val:
                return val, f"advanced_settings.{key}"

    for legacy_key in ("llm_model", "qwen_model"):
        val = str(main_cfg.get(legacy_key) or "").strip()
        if val:
            return val, legacy_key

    return DEFAULT_LLM_MODEL, "default"


def _resolve_base_url(
    main_cfg: Dict[str, Any],
    extra_cfg: Dict[str, Any],
    base_url_override: str,
) -> str:
    clean_override = base_url_override.strip()
    if clean_override:
        return clean_override.rstrip("/")

    extra_base = str(extra_cfg.get("llm_base_url") or "").strip()
    if extra_base:
        return extra_base.rstrip("/")

    adv = main_cfg.get("advanced_settings")
    if isinstance(adv, dict):
        val = str(adv.get("llm_base_url") or "").strip()
        if val:
            return val.rstrip("/")

    top_base = str(main_cfg.get("llm_base_url") or "").strip()
    if top_base:
        return top_base.rstrip("/")

    return DEFAULT_LLM_BASE_URL


def resolve_system_llm_config(
    *,
    config_path: Optional[Path] = None,
    extra_cfg: Optional[Dict[str, Any]] = None,
    model_override: str = "",
    base_url_override: str = "",
) -> Dict[str, Any]:
    """统一解析 Bio-Station 的 LLM API Key、模型名与 Base URL。"""
    main_cfg = read_main_config(config_path)
    extra = extra_cfg if isinstance(extra_cfg, dict) else {}
    api_key, key_source = _resolve_api_key(main_cfg)
    model, model_source = _resolve_model(main_cfg, extra, model_override)
    base_url = _resolve_base_url(main_cfg, extra, base_url_override)
    return {
        "api_key": api_key,
        "model": model,
        "base_url": base_url,
        "configured": bool(api_key),
        "key_source": key_source,
        "model_source": model_source,
    }


def strip_think_tags(text: str) -> str:
    """移除推理模型输出的 <think>...</think> 思考段。"""
    if not isinstance(text, str):
        return ""
    return _THINK_TAG_RE.sub("", text).strip()


def format_llm_http_error(status_code: int, body_text: str, model: str) -> str:
    """将上游 LLM 接口 HTTP 错误转为简明中文诊断提示（截断且不回显密钥）。"""
    detail = ""
    raw = (body_text or "").strip()
    if raw:
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                err_obj = parsed.get("error")
                if isinstance(err_obj, dict):
                    detail = str(err_obj.get("message") or err_obj.get("code") or "")
                else:
                    detail = str(parsed.get("message") or err_obj or "")
        except json.JSONDecodeError:
            detail = raw
    detail = " ".join(detail.split())[:200]
    lower = detail.lower()

    if any(k in lower for k in ("arrearage", "overdue-payment", "freetieronly", "quota")):
        return f"模型账户欠费或额度不足（HTTP {status_code}）：{detail}"
    if status_code == 401 or "invalid_api_key" in lower or "incorrect api key" in lower:
        return "API Key 无效或已失效，请检查「系统设置 → AI 翻译配置」中的 DashScope API Key"
    if status_code == 402:
        return f"模型账户余额或额度不足（HTTP {status_code}）"
    if status_code == 404 or "model_not_found" in lower:
        return f"未找到模型「{model}」或接口地址不正确（HTTP {status_code}）：{detail}"
    if status_code == 429:
        return "请求过于频繁或触发限流（HTTP 429），请稍后重试"
    if detail:
        return f"上游模型服务返回异常（HTTP {status_code}）：{detail}"
    return f"上游模型服务返回 HTTP {status_code}"
