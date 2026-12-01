# -*- coding: utf-8 -*-
"""
在线文档链接智能解析器 (url_parser.py)。

支持自动提取：
1. 腾讯文档个人版 (`docs.qq.com`) 与企业版 (`saas.docs.qq.com` / `*.docs.qq.com`) 的文档 File ID、类型及工作表标签；
2. 飞书文档/多维表格 (`*.feishu.cn` / `*.larkoffice.com`) 的 App Token 与 Table ID。
"""
from __future__ import annotations

import re
from typing import Any, Dict
from urllib.parse import parse_qs, urlparse

from src.core.http_guard import validate_http_url

_TENCENT_PATH_RE = re.compile(
    r"^/(sheet|smartsheet|doc|slide|pdf|form)/([A-Za-z0-9_-]{6,128})",
    re.IGNORECASE,
)
_FEISHU_BASE_RE = re.compile(
    r"^/(?:base|sheets|wiki)/([A-Za-z0-9_-]{6,128})",
    re.IGNORECASE,
)


def _first_query(query: Dict[str, list[str]], *keys: str) -> str:
    for key in keys:
        vals = query.get(key)
        if vals and str(vals[0]).strip():
            return str(vals[0]).strip()
    return ""


def _parse_tencent_url(normalized_url: str, host: str, path: str, query: Dict[str, list[str]]) -> Dict[str, Any]:
    is_enterprise = host == "saas.docs.qq.com" or host.endswith(".docs.qq.com")
    if host == "docs.qq.com":
        is_enterprise = False

    match = _TENCENT_PATH_RE.match(path)
    doc_type = match.group(1).lower() if match else "sheet"
    file_id = match.group(2) if match else _first_query(query, "file_id", "padId", "id")
    sheet_id = _first_query(query, "tab", "sheet", "sheetId")

    suggested_config: Dict[str, Any] = {
        "doc_url": normalized_url,
        "file_id": file_id,
        "doc_type": "smartsheet" if doc_type == "smartsheet" else "sheet",
    }
    edition_label = "企业版" if is_enterprise else "个人版"
    if file_id:
        notes = (
            f"已识别腾讯文档{edition_label}（{doc_type}），已提取文档 ID：{file_id}。"
            "推荐使用「腾讯文档扫码直连」通过浏览器微信/企业微信扫码读取，无需企业管理员审批开放平台应用。"
        )
    else:
        notes = f"识别为腾讯文档{edition_label}域名，但链接路径中未解析到文档 ID，请确认复制了完整文档分享链接。"

    return {
        "provider": "tencent_docs",
        "recommended_plugin_id": "tencent_docs_browser",
        "is_enterprise": is_enterprise,
        "doc_type": doc_type,
        "file_id": file_id,
        "sheet_id": sheet_id,
        "table_id": "",
        "normalized_url": normalized_url,
        "suggested_config": suggested_config,
        "notes": notes,
    }


def _parse_feishu_url(normalized_url: str, host: str, path: str, query: Dict[str, list[str]]) -> Dict[str, Any]:
    match = _FEISHU_BASE_RE.match(path)
    app_token = match.group(1) if match else ""
    table_id = _first_query(query, "table", "table_id")
    suggested_config: Dict[str, Any] = {
        "app_token": app_token,
        "table_id": table_id,
    }
    if "larkoffice.com" in host:
        suggested_config["api_base_url"] = "https://open.larksuite.com"

    notes = (
        f"已识别飞书在线表格/多维表格（App Token：{app_token or '未提取'}，"
        f"Table ID：{table_id or '未指定'}）。"
    )
    return {
        "provider": "feishu",
        "recommended_plugin_id": "feishu_bitable",
        "is_enterprise": True,
        "doc_type": "bitable",
        "file_id": app_token,
        "sheet_id": table_id,
        "table_id": table_id,
        "normalized_url": normalized_url,
        "suggested_config": suggested_config,
        "notes": notes,
    }


def parse_online_doc_url(raw_url: str) -> Dict[str, Any]:
    """校验并从在线文档链接中解析平台类型、文档 ID、工作表标识与推荐连接器。"""
    normalized_url = validate_http_url(str(raw_url or "").strip(), allowed_schemes=("http", "https"))
    parsed = urlparse(normalized_url)
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""
    query = parse_qs(parsed.query)

    if host == "docs.qq.com" or host.endswith(".docs.qq.com"):
        return _parse_tencent_url(normalized_url, host, path, query)
    if host.endswith(".feishu.cn") or host == "feishu.cn" or host.endswith(".larkoffice.com"):
        return _parse_feishu_url(normalized_url, host, path, query)

    return {
        "provider": "unknown",
        "recommended_plugin_id": "",
        "is_enterprise": False,
        "doc_type": "unknown",
        "file_id": "",
        "sheet_id": "",
        "table_id": "",
        "normalized_url": normalized_url,
        "suggested_config": {"doc_url": normalized_url},
        "notes": "暂未匹配到腾讯文档或飞书链接规则，建议直接使用网页复制后「从剪贴板快速粘贴同步」或本地导出 Excel 导入。",
    }
