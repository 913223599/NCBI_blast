# -*- coding: utf-8 -*-
"""检测报告 LLM API 直连通道（复用 Bio-Station 系统配置与 http_guard）。"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from src.core.llm_config import (
    format_llm_http_error,
    resolve_system_llm_config,
    strip_think_tags,
)

from . import ai_bridge as AB
from . import knowledge_contract as KC
from .paths import load_report_config

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "你是第三方微生物检测实验室的正式检测报告撰写专家。"
    "正文全程采用简明、客观、精确的中文科技检测报告书面语与第三人称陈述句，"
    "保持专业严谨语域，不使用日常对话、口语缩略、第二人称祈使语气、空泛套话及内部实验返工措辞。"
    "仅输出符合 QCHI-KNOWLEDGE-1.1 规范的 JSON 对象，不要包含代码围栏或额外说明。"
)


def _is_reasoning_model(model: str) -> bool:
    low = model.lower()
    return any(tag in low for tag in ("deepseek-r1", "qwq", "o1-", "o3-"))


def _resolve_llm_credentials(
    model_override: str = "",
    base_url_override: str = "",
) -> tuple[str, str, str]:
    """按优先级解析 LLM API Key、模型名与 Base URL。"""
    resolved = resolve_system_llm_config(
        extra_cfg=load_report_config(),
        model_override=model_override,
        base_url_override=base_url_override,
    )
    return str(resolved["api_key"]), str(resolved["model"]), str(resolved["base_url"])


def get_llm_status() -> Dict[str, Any]:
    """返回当前生效的 LLM 配置脱敏状态（不含 API Key）。"""
    resolved = resolve_system_llm_config(extra_cfg=load_report_config())
    return {
        "configured": bool(resolved["configured"]),
        "model": str(resolved["model"]),
        "base_url": str(resolved["base_url"]),
        "key_source": str(resolved["key_source"]),
        "model_source": str(resolved["model_source"]),
    }


def _call_via_httpx(endpoint: str, api_key: str, model: str, messages: list[dict[str, str]]) -> str:
    import httpx

    payload: Dict[str, Any] = {"model": model, "messages": messages}
    if not _is_reasoning_model(model):
        payload["temperature"] = 0.2
    try:
        with httpx.Client(timeout=120.0, follow_redirects=False) as client:
            resp = client.post(
                endpoint,
                headers={"Authorization": f"Bearer {api_key}"},
                json=payload,
            )
    except httpx.TimeoutException as exc:
        raise ValueError("请求模型服务超时，请稍后重试或切换其他 AI 通道") from exc
    except httpx.HTTPError as exc:
        raise ValueError(f"无法连接模型服务：{exc}") from exc

    if resp.status_code >= 300:
        raise ValueError(format_llm_http_error(resp.status_code, resp.text, model))
    try:
        raw_content = str(resp.json()["choices"][0]["message"]["content"] or "")
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ValueError("上游模型响应格式异常，缺少有效文本内容") from exc
    cleaned = strip_think_tags(raw_content)
    if not cleaned:
        raise ValueError("模型未返回有效文本，请重试或切换模型")
    return cleaned


def _call_openai_compatible(prompt: str, api_key: str, model: str, base_url: str) -> str:
    """经 http_guard 校验 URL 后使用 OpenAI 兼容协议请求模型（缺 openai SDK 时回退 httpx）。"""
    from src.core.http_guard import validate_http_url

    clean_base = base_url.rstrip("/")
    endpoint = f"{clean_base}/chat/completions"
    validate_http_url(endpoint)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": prompt},
    ]
    try:
        import openai
    except ImportError:
        logger.debug("当前环境未安装 openai SDK，改用 httpx 请求兼容端点")
        return _call_via_httpx(endpoint, api_key, model, messages)

    try:
        client = openai.OpenAI(api_key=api_key, base_url=clean_base, timeout=120.0, max_retries=2)
        kwargs: Dict[str, Any] = {"model": model, "messages": messages}
        if not _is_reasoning_model(model):
            kwargs["temperature"] = 0.2
        resp = client.chat.completions.create(**kwargs)
        raw_content = str(resp.choices[0].message.content or "")
    except openai.APIStatusError as exc:
        body = ""
        try:
            body = exc.response.text
        except Exception as read_exc:
            logger.debug("读取上游错误响应体失败: %s", read_exc)
        raise ValueError(format_llm_http_error(exc.status_code, body or str(exc), model)) from exc
    except openai.APITimeoutError as exc:
        raise ValueError("请求模型服务超时，请稍后重试或切换其他 AI 通道") from exc
    except openai.APIConnectionError as exc:
        raise ValueError(f"无法连接模型服务（{clean_base}），请检查网络或代理设置") from exc
    except Exception as exc:
        raise ValueError(f"调用模型服务失败：{exc}") from exc

    cleaned = strip_think_tags(raw_content)
    if not cleaned:
        raise ValueError("模型未返回有效文本，请重试或切换模型")
    return cleaned


def generate_knowledge_via_llm(
    prompt: str,
    task_id: str,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    base_url: Optional[str] = None,
) -> Dict[str, Any]:
    """直连 LLM API 生成三节九段草稿并返回结构化识别与校验结果。"""
    from src.core.http_guard import validate_http_url

    resolved_key, resolved_model, resolved_base = _resolve_llm_credentials(
        model_override=model or "",
        base_url_override=base_url or "",
    )
    final_key = (api_key if api_key is not None else resolved_key).strip()
    validate_http_url(f"{resolved_base.rstrip('/')}/chat/completions")
    if not final_key:
        raise ValueError("未配置 LLM API Key，请先在「系统设置 → AI 翻译配置」中填写 DashScope API Key，或改用其他 AI 通道")

    full_prompt = f'{prompt}\n本次报告任务编号：{task_id}。将输出JSON中的task_id填写为"{task_id}"。'
    raw_reply = _call_openai_compatible(full_prompt, final_key, resolved_model, resolved_base)
    recognition = AB.recognize(raw_reply, expected_contract=KC.contract(), task_id=task_id)
    return {
        "task_id": task_id,
        "model": resolved_model,
        "raw": raw_reply,
        "recognition": recognition,
    }
