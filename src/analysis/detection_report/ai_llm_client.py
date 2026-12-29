# -*- coding: utf-8 -*-
"""检测报告 LLM API 直连通道（复用 Bio-Station 现有配置与 http_guard）。"""
from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

from . import ai_bridge as AB
from . import knowledge_contract as KC
from .paths import PROJECT_ROOT, load_report_config

logger = logging.getLogger(__name__)


def _resolve_llm_credentials(
    model_override: str = "",
    base_url_override: str = "",
) -> tuple[str, str, str]:
    """按优先级解析 LLM API Key、模型名与 Base URL。"""
    rpt_cfg = load_report_config()
    api_key = ""
    model = model_override.strip() or str(rpt_cfg.get("llm_model") or "").strip()
    base_url = base_url_override.strip() or str(rpt_cfg.get("llm_base_url") or "").strip()

    main_cfg_path = PROJECT_ROOT / "config.json"
    if main_cfg_path.is_file():
        try:
            main_cfg = json.loads(main_cfg_path.read_text(encoding="utf-8"))
            if isinstance(main_cfg, dict):
                api_key = str(
                    main_cfg.get("llm_api_key")
                    or main_cfg.get("openai_api_key")
                    or main_cfg.get("qwen_api_key")
                    or main_cfg.get("dashscope_api_key")
                    or ""
                ).strip()
                if not model:
                    model = str(main_cfg.get("llm_model") or main_cfg.get("qwen_model") or "qwen-plus").strip()
                if not base_url:
                    base_url = str(
                        main_cfg.get("llm_base_url")
                        or "https://dashscope.aliyuncs.com/compatible-mode/v1"
                    ).strip()
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("读取 config.json 获取 LLM 凭据失败: %s", exc)

    if not model:
        model = "qwen-plus"
    if not base_url:
        base_url = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    return api_key, model, base_url


def _call_openai_compatible(prompt: str, api_key: str, model: str, base_url: str) -> str:
    """经 http_guard 校验 URL 后使用 OpenAI 兼容协议请求模型。"""
    from src.core.http_guard import validate_http_url

    clean_base = base_url.rstrip("/")
    validate_http_url(f"{clean_base}/chat/completions")
    try:
        from openai import OpenAI

        client = OpenAI(api_key=api_key, base_url=clean_base, timeout=120.0)
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "仅输出符合 QCHI-KNOWLEDGE-1.1 规范的 JSON 对象，不要包含代码围栏或额外说明。"},
                {"role": "user", "content": prompt},
            ],
            temperature=0.2,
        )
        return str(resp.choices[0].message.content or "")
    except ImportError as exc:
        raise ValueError("当前环境未安装 openai SDK，请安装 requirements.txt 或切换其他 AI 通道") from exc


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
        raise ValueError("未配置 LLM API Key，请先在系统设置中填写，或改用 Electron 内置窗口 / 浏览器扩展")

    full_prompt = f'{prompt}\n本次报告任务编号：{task_id}。将输出JSON中的task_id填写为"{task_id}"。'
    raw_reply = _call_openai_compatible(full_prompt, final_key, resolved_model, resolved_base)
    recognition = AB.recognize(raw_reply, expected_contract=KC.contract(), task_id=task_id)
    return {
        "task_id": task_id,
        "model": resolved_model,
        "raw": raw_reply,
        "recognition": recognition,
    }
