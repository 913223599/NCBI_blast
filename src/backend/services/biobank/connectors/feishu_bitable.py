# -*- coding: utf-8 -*-
"""
飞书开放平台多维表格 / 电子表格连接器 (FeishuBitableConnector, plugin_id="feishu_bitable")。

全部远端请求均通过 `src.core.http_guard` 执行协议校验与安全打开。
支持自动获取 `tenant_access_token`、列举数据表/工作表、分页拉取多维表格记录并展平富文本/数组字段。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
from typing import Any, Dict, List, Optional

from src.core.http_guard import build_safe_request, safe_urlopen, validate_http_url

from .base import (
    BaseDocConnector,
    ConfigFieldSchema,
    ConnectionTestResult,
    ConnectorManifest,
    SheetMeta,
    TabularDataset,
)

_DEFAULT_FEISHU_API_BASE = "https://open.feishu.cn/open-apis"


def _flatten_feishu_value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        if not value:
            return ""
        # 富文本片段列表 [{"type": "text", "text": "..."}] 或选项/人员列表
        if all(isinstance(item, dict) and "text" in item and len(item) <= 3 for item in value):
            joined = "".join(str(item.get("text") or "") for item in value)
            if joined:
                return joined
        parts: List[str] = []
        for item in value:
            if isinstance(item, dict):
                candidate = item.get("text") or item.get("name") or item.get("en_name") or item.get("value") or item.get("link")
                parts.append(str(candidate) if candidate is not None else json.dumps(item, ensure_ascii=False))
            else:
                parts.append(str(item))
        return ", ".join(p for p in parts if p != "")
    if isinstance(value, dict):
        for key in ("text", "name", "en_name", "value", "link"):
            if key in value and value[key] is not None:
                return str(value[key])
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _feishu_request_json(
    url: str,
    *,
    method: str = "GET",
    headers: Optional[Dict[str, str]] = None,
    json_body: Optional[Dict[str, Any]] = None,
    timeout: float = 20.0,
) -> Dict[str, Any]:
    data_bytes = json.dumps(json_body, ensure_ascii=False).encode("utf-8") if json_body is not None else None
    req_headers = dict(headers or {})
    if json_body is not None and "Content-Type" not in req_headers:
        req_headers["Content-Type"] = "application/json; charset=utf-8"

    req = build_safe_request(url, data=data_bytes, headers=req_headers, method=method)
    try:
        with safe_urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            if exc.fp is not None:
                raw_err = exc.read()
                detail = raw_err.decode("utf-8", errors="replace")[:300]
        except Exception:
            detail = str(exc.reason or "")
        if exc.code == 401:
            raise PermissionError(f"飞书认证失效或 Token 无效 (401): {detail}") from exc
        if exc.code == 403:
            raise PermissionError(f"飞书应用权限不足 (403): {detail}") from exc
        raise RuntimeError(f"飞书 OpenAPI 请求失败 (HTTP {exc.code}): {detail}") from exc

    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    parsed = json.loads(text) if text.strip() else {}
    if not isinstance(parsed, dict):
        raise RuntimeError("飞书 OpenAPI 返回了非 JSON 对象响应")
    code = parsed.get("code", 0)
    if code not in (0, None):
        msg = str(parsed.get("msg") or code)
        raise RuntimeError(f"飞书 OpenAPI 业务错误 (code={code}): {msg}")
    return parsed


class FeishuBitableConnector(BaseDocConnector):
    """飞书多维表格与电子表格 OpenAPI 适配器。"""

    @property
    def manifest(self) -> ConnectorManifest:
        return ConnectorManifest(
            plugin_id="feishu_bitable",
            name="飞书多维表格 / 电子表格",
            version="1.0.0",
            description="使用飞书自建应用 AppID/AppSecret 读取多维表格数据表或飞书电子表格",
            category="online_docs",
            auth_type="app_secret",
            capabilities=["test_connection", "list_sheets", "fetch_sheet"],
            optional_dependencies=[],
            source_kind="builtin",
            config_schema=[
                ConfigFieldSchema(key="app_id", label="App ID", field_type="text", required=True),
                ConfigFieldSchema(key="app_secret", label="App Secret", field_type="password", required=True),
                ConfigFieldSchema(
                    key="app_token",
                    label="文档 App Token / Spreadsheet Token",
                    field_type="text",
                    required=True,
                ),
                ConfigFieldSchema(key="table_id", label="默认数据表 Table ID", field_type="text", required=False),
                ConfigFieldSchema(
                    key="doc_mode",
                    label="文档模式",
                    field_type="select",
                    required=False,
                    default="bitable",
                    options=[
                        {"label": "多维表格 (Bitable)", "value": "bitable"},
                        {"label": "电子表格 (Spreadsheet)", "value": "sheet"},
                    ],
                ),
                ConfigFieldSchema(
                    key="api_base_url",
                    label="飞书 OpenAPI 基础地址",
                    field_type="url",
                    required=False,
                    default=_DEFAULT_FEISHU_API_BASE,
                ),
            ],
        )

    def _get_tenant_token(self, config: Dict[str, Any], secrets: Dict[str, str]) -> str:
        app_id = str(config.get("app_id") or "").strip()
        app_secret = str(secrets.get("app_secret") or "").strip()
        if not app_id or not app_secret:
            raise ValueError("飞书连接器需要配置 app_id 与 app_secret")
        api_base = validate_http_url(str(config.get("api_base_url") or _DEFAULT_FEISHU_API_BASE)).rstrip("/")
        url = f"{api_base}/auth/v3/tenant_access_token/internal"
        payload = _feishu_request_json(
            url,
            method="POST",
            json_body={"app_id": app_id, "app_secret": app_secret},
        )
        token = str(payload.get("tenant_access_token") or "").strip()
        if not token:
            raise RuntimeError("飞书认证接口未返回 tenant_access_token")
        return token

    def _list_sheets_with_token(
        self,
        api_base: str,
        app_token: str,
        doc_mode: str,
        token: str,
    ) -> List[SheetMeta]:
        auth_headers = {"Authorization": f"Bearer {token}"}
        encoded_token = urllib.parse.quote(app_token, safe="")
        if doc_mode == "sheet":
            url = f"{api_base}/sheets/v3/spreadsheets/{encoded_token}/sheets/query"
            payload = _feishu_request_json(url, method="GET", headers=auth_headers)
            raw_data = payload.get("data")
            data: Dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
            raw_sheets = data.get("sheets") or []
            return [
                SheetMeta(
                    sheet_id=str(item.get("sheet_id") or ""),
                    title=str(item.get("title") or item.get("sheet_id") or ""),
                    row_count=int((item.get("grid_properties") or {}).get("row_count") or 0),
                    col_count=int((item.get("grid_properties") or {}).get("column_count") or 0),
                )
                for item in raw_sheets
                if isinstance(item, dict) and item.get("sheet_id")
            ]

        url = f"{api_base}/bitable/v1/apps/{encoded_token}/tables?page_size=100"
        payload = _feishu_request_json(url, method="GET", headers=auth_headers)
        raw_data = payload.get("data")
        data = raw_data if isinstance(raw_data, dict) else {}
        items = data.get("items") or []
        return [
            SheetMeta(
                sheet_id=str(item.get("table_id") or ""),
                title=str(item.get("name") or item.get("table_id") or ""),
                row_count=0,
                col_count=0,
            )
            for item in items
            if isinstance(item, dict) and item.get("table_id")
        ]

    def test_connection(self, config: Dict[str, Any], secrets: Dict[str, str]) -> ConnectionTestResult:
        try:
            sheets = self.list_sheets(config, secrets)
            return ConnectionTestResult(
                ok=True,
                message=f"飞书连接成功，发现 {len(sheets)} 个数据表",
                details={"sheet_count": len(sheets), "sheets": [s.model_dump() for s in sheets[:10]]},
            )
        except Exception as exc:
            return ConnectionTestResult(ok=False, message=str(exc))

    def list_sheets(self, config: Dict[str, Any], secrets: Dict[str, str]) -> List[SheetMeta]:
        app_token = str(config.get("app_token") or "").strip()
        if not app_token:
            raise ValueError("缺少飞书 app_token 配置")
        api_base = validate_http_url(str(config.get("api_base_url") or _DEFAULT_FEISHU_API_BASE)).rstrip("/")
        doc_mode = str(config.get("doc_mode") or "bitable").strip().lower()
        token = self._get_tenant_token(config, secrets)
        return self._list_sheets_with_token(api_base, app_token, doc_mode, token)

    def fetch_sheet(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        sheet_id: Optional[str] = None,
        **kwargs: Any,
    ) -> TabularDataset:
        del kwargs
        app_token = str(config.get("app_token") or "").strip()
        if not app_token:
            raise ValueError("缺少飞书 app_token 配置")
        api_base = validate_http_url(str(config.get("api_base_url") or _DEFAULT_FEISHU_API_BASE)).rstrip("/")
        doc_mode = str(config.get("doc_mode") or "bitable").strip().lower()
        token = self._get_tenant_token(config, secrets)

        target_id = (sheet_id or str(config.get("table_id") or "").strip()) or ""
        if not target_id:
            sheets = self._list_sheets_with_token(api_base, app_token, doc_mode, token)
            if not sheets:
                return TabularDataset(headers=[], rows=[], source_label=f"feishu:{app_token}")
            target_id = sheets[0].sheet_id

        if doc_mode == "sheet":
            return self._fetch_spreadsheet(api_base, app_token, target_id, token)
        return self._fetch_bitable(api_base, app_token, target_id, token)

    def _fetch_spreadsheet(
        self,
        api_base: str,
        app_token: str,
        sheet_id: str,
        token: str,
    ) -> TabularDataset:
        url = (
            f"{api_base}/sheets/v2/spreadsheets/{urllib.parse.quote(app_token, safe='')}"
            f"/values/{urllib.parse.quote(sheet_id, safe='')}"
        )
        payload = _feishu_request_json(url, method="GET", headers={"Authorization": f"Bearer {token}"})
        raw_data = payload.get("data")
        data: Dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
        raw_vr = data.get("valueRange")
        value_range: Dict[str, Any] = raw_vr if isinstance(raw_vr, dict) else {}
        raw_values = value_range.get("values") or []
        if not isinstance(raw_values, list) or not raw_values:
            return TabularDataset(headers=[], rows=[], source_label=f"feishu_sheet:{app_token}:{sheet_id}")

        headers = [str(_flatten_feishu_value(c)).strip() for c in raw_values[0]]
        width = len(headers)
        rows: List[List[Any]] = []
        for raw_row in raw_values[1:]:
            if isinstance(raw_row, list):
                flat = [_flatten_feishu_value(c) for c in raw_row[:width]]
                flat.extend([""] * max(0, width - len(flat)))
                rows.append(flat)
        return TabularDataset(
            headers=headers,
            rows=rows,
            source_label=f"feishu_sheet:{app_token}:{sheet_id}",
            raw_payload=payload,
        )

    def _fetch_bitable(
        self,
        api_base: str,
        app_token: str,
        table_id: str,
        token: str,
    ) -> TabularDataset:
        auth_headers = {"Authorization": f"Bearer {token}"}
        encoded_app = urllib.parse.quote(app_token, safe="")
        encoded_table = urllib.parse.quote(table_id, safe="")

        all_items: List[Dict[str, Any]] = []
        page_token: Optional[str] = None
        while True:
            query = {"page_size": "500"}
            if page_token:
                query["page_token"] = page_token
            url = f"{api_base}/bitable/v1/apps/{encoded_app}/tables/{encoded_table}/records?{urllib.parse.urlencode(query)}"
            payload = _feishu_request_json(url, method="GET", headers=auth_headers)
            raw_data = payload.get("data")
            data: Dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
            items = data.get("items") or []
            if isinstance(items, list):
                all_items.extend(item for item in items if isinstance(item, dict))
            if not data.get("has_more"):
                break
            next_token = str(data.get("page_token") or "").strip()
            if not next_token or next_token == page_token:
                break
            page_token = next_token

        headers: List[str] = []
        seen: set[str] = set()
        for item in all_items:
            fields = item.get("fields")
            if isinstance(fields, dict):
                for key in fields.keys():
                    key_s = str(key)
                    if key_s not in seen:
                        seen.add(key_s)
                        headers.append(key_s)

        rows: List[List[Any]] = []
        for item in all_items:
            raw_fields = item.get("fields")
            row_fields: Dict[str, Any] = raw_fields if isinstance(raw_fields, dict) else {}
            rows.append([_flatten_feishu_value(row_fields.get(h)) for h in headers])

        return TabularDataset(
            headers=headers,
            rows=rows,
            source_label=f"feishu_bitable:{app_token}:{table_id}",
            raw_payload={"record_count": len(all_items)},
        )
