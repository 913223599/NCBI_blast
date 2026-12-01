# -*- coding: utf-8 -*-
"""
腾讯文档开放平台 OpenAPI V2 连接器 (TencentDocsConnector, plugin_id="tencent_docs_openapi")。

全部远端请求均通过 `src.core.http_guard` 执行协议校验与安全打开。
支持 OAuth2 授权 URL 构造、授权码换取 Token、工作表列举与表格/智能表数据拉取。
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

_DEFAULT_AUTH_URL = "https://docs.qq.com/oauth/v2/authorize"
_DEFAULT_TOKEN_URL = "https://docs.qq.com/oauth/v2/token"
_DEFAULT_API_BASE = "https://docs.qq.com/openapi"
_DEFAULT_REDIRECT_URI = "http://127.0.0.1:8765/api/biobank/oauth/callback"


def _read_http_error_body(exc: urllib.error.HTTPError) -> str:
    try:
        if exc.fp is not None:
            raw = exc.read()
            if isinstance(raw, (bytes, bytearray)):
                return raw.decode("utf-8", errors="replace")[:300]
            return str(raw)[:300]
    except Exception:
        return exc.reason if isinstance(exc.reason, str) else ""
    return exc.reason if isinstance(exc.reason, str) else ""


def _http_json_request(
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
            raw_bytes = resp.read()
    except urllib.error.HTTPError as exc:
        body = _read_http_error_body(exc)
        if exc.code == 401:
            raise PermissionError(f"腾讯文档授权已失效或未授权 (401)，请重新执行 OAuth2 授权: {body}") from exc
        if exc.code == 403:
            raise PermissionError(f"腾讯文档访问权限不足或企业资质/Scope 未开通 (403): {body}") from exc
        raise RuntimeError(f"腾讯文档 API 请求失败 (HTTP {exc.code}): {body}") from exc

    text = raw_bytes.decode("utf-8", errors="replace") if isinstance(raw_bytes, (bytes, bytearray)) else str(raw_bytes)
    parsed = json.loads(text) if text.strip() else {}
    if not isinstance(parsed, dict):
        raise RuntimeError("腾讯文档 API 返回了非 JSON 对象载荷")

    ret_code = parsed.get("ret", parsed.get("code", 0))
    if ret_code not in (None, 0, "0"):
        msg = str(parsed.get("msg") or parsed.get("message") or parsed.get("error_description") or ret_code)
        if str(ret_code) in {"401", "10001"}:
            raise PermissionError(f"腾讯文档授权失败 (401/{ret_code}): {msg}")
        if str(ret_code) in {"403", "10003"}:
            raise PermissionError(f"腾讯文档权限或企业资质不足 (403/{ret_code}): {msg}")
        raise RuntimeError(f"腾讯文档 API 业务异常 ({ret_code}): {msg}")
    return parsed


def _flatten_smartsheet_cell(val: Any) -> Any:
    if val is None:
        return ""
    if isinstance(val, (str, int, float, bool)):
        return val
    if isinstance(val, list):
        parts: List[str] = []
        for item in val:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("name") or item.get("value") or ""))
            else:
                parts.append(str(item))
        return ", ".join(p for p in parts if p)
    if isinstance(val, dict):
        for key in ("text", "name", "value", "link"):
            if key in val and val[key] is not None:
                return str(val[key])
        return json.dumps(val, ensure_ascii=False)
    return str(val)


def _extract_data_dict(payload: Dict[str, Any]) -> Dict[str, Any]:
    raw = payload.get("data")
    return raw if isinstance(raw, dict) else payload


def _extract_clean_file_id(raw_value: Any) -> str:
    text = str(raw_value or "").strip()
    if not text:
        return ""
    if text.lower().startswith(("http://", "https://")):
        from .url_parser import parse_online_doc_url

        parsed = parse_online_doc_url(text)
        extracted = str(parsed.get("file_id") or "").strip()
        if extracted:
            return extracted
    return text


def _extract_smartsheet_dataset(
    payload: Dict[str, Any],
    *,
    source_label: str,
    source_url: Optional[str],
) -> TabularDataset:
    data = _extract_data_dict(payload)
    raw_fields = data.get("fields") or []
    raw_records = data.get("records") or data.get("items") or []

    headers: List[str] = []
    for fld in raw_fields:
        if isinstance(fld, dict):
            title = str(fld.get("field_title") or fld.get("title") or fld.get("name") or fld.get("field_id") or "")
            if title:
                headers.append(title)
        elif isinstance(fld, str) and fld:
            headers.append(fld)

    if not headers and isinstance(raw_records, list):
        seen: set[str] = set()
        for rec in raw_records:
            vals = rec.get("values") if isinstance(rec, dict) and isinstance(rec.get("values"), dict) else rec
            if isinstance(vals, dict):
                for key in vals.keys():
                    key_s = str(key)
                    if key_s not in seen:
                        seen.add(key_s)
                        headers.append(key_s)

    rows: List[List[Any]] = []
    if isinstance(raw_records, list):
        for rec in raw_records:
            if not isinstance(rec, dict):
                continue
            vals = rec.get("values") if isinstance(rec.get("values"), dict) else rec
            if isinstance(vals, dict):
                rows.append([_flatten_smartsheet_cell(vals.get(h)) for h in headers])

    return TabularDataset(
        headers=headers,
        rows=rows,
        source_label=source_label,
        source_url=source_url,
        raw_payload=payload,
    )


class TencentDocsConnector(BaseDocConnector):
    """腾讯文档开放平台 OpenAPI V2 适配器。"""

    @property
    def manifest(self) -> ConnectorManifest:
        return ConnectorManifest(
            plugin_id="tencent_docs_openapi",
            name="腾讯文档 OpenAPI V2",
            version="1.0.0",
            description="基于腾讯文档开放平台 OAuth2 授权读取在线表格与智能表格记录",
            category="online_docs",
            auth_type="oauth2",
            capabilities=["test_connection", "list_sheets", "fetch_sheet", "oauth2"],
            optional_dependencies=[],
            source_kind="builtin",
            config_schema=[
                ConfigFieldSchema(
                    key="file_id",
                    label="文档 File ID",
                    field_type="text",
                    required=True,
                    placeholder="从文档链接 /sheet/<FileID> 自动提取，例如 DExampleSheetId0001",
                    help_text="在上方智能链接解析框粘贴腾讯文档链接即可自动提取，也可直接从 URL 路径复制。",
                ),
                ConfigFieldSchema(
                    key="doc_type",
                    label="文档类型",
                    field_type="select",
                    required=False,
                    default="sheet",
                    options=[
                        {"label": "在线表格 (Sheet)", "value": "sheet"},
                        {"label": "智能表格 (Smartsheet)", "value": "smartsheet"},
                    ],
                ),
                ConfigFieldSchema(
                    key="client_id",
                    label="Client ID (AppID)",
                    field_type="text",
                    required=True,
                    placeholder="仅企业自建应用可用；个人建议改用【腾讯文档扫码直连】",
                    help_text="需企业管理员在腾讯文档开放平台创建自建应用后获取。无管理员权限请改用扫码直连或剪贴板同步。",
                ),
                ConfigFieldSchema(
                    key="client_secret",
                    label="Client Secret",
                    field_type="password",
                    required=True,
                    placeholder="请输入开放平台应用密钥",
                ),
                ConfigFieldSchema(
                    key="redirect_uri",
                    label="OAuth2 回调地址",
                    field_type="url",
                    required=False,
                    advanced=True,
                    default=_DEFAULT_REDIRECT_URI,
                    help_text="需在开放平台应用后台白名单中登记完全一致的回调 URL。",
                ),
                ConfigFieldSchema(
                    key="oauth_authorize_url",
                    label="OAuth2 授权地址",
                    field_type="url",
                    required=False,
                    advanced=True,
                    default=_DEFAULT_AUTH_URL,
                ),
                ConfigFieldSchema(
                    key="oauth_token_url",
                    label="OAuth2 Token 交换地址",
                    field_type="url",
                    required=False,
                    advanced=True,
                    default=_DEFAULT_TOKEN_URL,
                ),
                ConfigFieldSchema(
                    key="api_base_url",
                    label="OpenAPI 基础地址",
                    field_type="url",
                    required=False,
                    advanced=True,
                    default=_DEFAULT_API_BASE,
                ),
                ConfigFieldSchema(
                    key="access_token",
                    label="Access Token (可选)",
                    field_type="password",
                    required=False,
                    advanced=True,
                    help_text="由 OAuth2 授权流程自动生成或手动填入的访问令牌。",
                ),
                ConfigFieldSchema(
                    key="refresh_token",
                    label="Refresh Token (可选)",
                    field_type="password",
                    required=False,
                    advanced=True,
                ),
                ConfigFieldSchema(
                    key="open_id",
                    label="Open ID (可选)",
                    field_type="password",
                    required=False,
                    advanced=True,
                ),
            ],
        )

    def _auth_headers(self, config: Dict[str, Any], secrets: Dict[str, str]) -> Dict[str, str]:
        token = str(secrets.get("access_token") or "").strip()
        if not token:
            raise PermissionError("缺少腾讯文档 access_token，请先完成 OAuth2 授权")
        headers: Dict[str, str] = {
            "Access-Token": token,
            "Authorization": f"Bearer {token}",
        }
        client_id = str(config.get("client_id") or "").strip()
        open_id = str(secrets.get("open_id") or "").strip()
        if client_id:
            headers["Client-Id"] = client_id
        if open_id:
            headers["Open-Id"] = open_id
        return headers

    def build_auth_url(self, config: Dict[str, Any], state: Optional[str] = None) -> str:
        client_id = str(config.get("client_id") or "").strip()
        if not client_id:
            raise ValueError("生成腾讯文档 OAuth2 授权 URL 需要配置 client_id")
        base_url = validate_http_url(str(config.get("oauth_authorize_url") or _DEFAULT_AUTH_URL))
        redirect_uri = str(config.get("redirect_uri") or _DEFAULT_REDIRECT_URI).strip()
        validate_http_url(redirect_uri)

        params = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": "all",
        }
        if state:
            params["state"] = state
        sep = "&" if "?" in base_url else "?"
        return f"{base_url}{sep}{urllib.parse.urlencode(params)}"

    def exchange_oauth_code(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        code: str,
    ) -> Dict[str, str]:
        auth_code = str(code or "").strip()
        if not auth_code:
            raise ValueError("OAuth2 授权码 code 不能为空")
        client_id = str(config.get("client_id") or "").strip()
        client_secret = str(secrets.get("client_secret") or "").strip()
        if not client_id or not client_secret:
            raise ValueError("换取腾讯文档 Token 需要配置 client_id 与 client_secret")

        token_url = validate_http_url(str(config.get("oauth_token_url") or _DEFAULT_TOKEN_URL))
        redirect_uri = str(config.get("redirect_uri") or _DEFAULT_REDIRECT_URI).strip()
        payload = _http_json_request(
            token_url,
            method="POST",
            json_body={
                "client_id": client_id,
                "client_secret": client_secret,
                "redirect_uri": redirect_uri,
                "grant_type": "authorization_code",
                "code": auth_code,
            },
        )
        token_data = _extract_data_dict(payload)
        access_token = str(token_data.get("access_token") or "").strip()
        if not access_token:
            raise RuntimeError("腾讯文档 Token 接口未返回有效的 access_token")

        result: Dict[str, str] = {"access_token": access_token}
        if token_data.get("refresh_token"):
            result["refresh_token"] = str(token_data["refresh_token"])
        if token_data.get("open_id") or token_data.get("openid"):
            result["open_id"] = str(token_data.get("open_id") or token_data.get("openid"))
        return result

    def test_connection(self, config: Dict[str, Any], secrets: Dict[str, str]) -> ConnectionTestResult:
        try:
            sheets = self.list_sheets(config, secrets)
            return ConnectionTestResult(
                ok=True,
                message=f"腾讯文档连接成功，发现 {len(sheets)} 个工作表",
                details={"sheet_count": len(sheets), "sheets": [s.model_dump() for s in sheets[:10]]},
            )
        except Exception as exc:
            return ConnectionTestResult(ok=False, message=str(exc))

    def list_sheets(self, config: Dict[str, Any], secrets: Dict[str, str]) -> List[SheetMeta]:
        file_id = _extract_clean_file_id(config.get("file_id"))
        if not file_id:
            raise ValueError("缺少腾讯文档 file_id 配置")
        api_base = validate_http_url(str(config.get("api_base_url") or _DEFAULT_API_BASE)).rstrip("/")
        doc_type = str(config.get("doc_type") or "sheet").strip().lower()
        prefix = "smartsheet" if doc_type == "smartsheet" else "sheet"
        url = f"{api_base}/{prefix}/v2/files/{urllib.parse.quote(file_id, safe='')}/sheets"
        payload = _http_json_request(url, method="GET", headers=self._auth_headers(config, secrets))

        data = _extract_data_dict(payload)
        raw_sheets = data.get("sheets") or data.get("list") or []
        metas: List[SheetMeta] = []
        if isinstance(raw_sheets, list):
            for item in raw_sheets:
                if not isinstance(item, dict):
                    continue
                sid = str(item.get("sheet_id") or item.get("id") or "")
                title = str(item.get("title") or item.get("name") or sid)
                if sid:
                    metas.append(
                        SheetMeta(
                            sheet_id=sid,
                            title=title,
                            row_count=int(item.get("row_count") or 0),
                            col_count=int(item.get("col_count") or 0),
                        )
                    )
        return metas

    def fetch_sheet(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        sheet_id: Optional[str] = None,
        **kwargs: Any,
    ) -> TabularDataset:
        del kwargs
        file_id = _extract_clean_file_id(config.get("file_id"))
        if not file_id:
            raise ValueError("缺少腾讯文档 file_id 配置")
        api_base = validate_http_url(str(config.get("api_base_url") or _DEFAULT_API_BASE)).rstrip("/")
        doc_type = str(config.get("doc_type") or "sheet").strip().lower()

        target_sheet = (sheet_id or "").strip()
        if not target_sheet:
            sheets = self.list_sheets(config, secrets)
            if not sheets:
                return TabularDataset(headers=[], rows=[], source_label=f"tencent_docs:{file_id}")
            target_sheet = sheets[0].sheet_id

        headers = self._auth_headers(config, secrets)
        source_url = f"https://docs.qq.com/{'smartsheet' if doc_type == 'smartsheet' else 'sheet'}/{file_id}"
        if doc_type == "smartsheet":
            url = (
                f"{api_base}/smartsheet/v2/files/{urllib.parse.quote(file_id, safe='')}"
                f"/sheets/{urllib.parse.quote(target_sheet, safe='')}/records"
            )
            payload = _http_json_request(url, method="GET", headers=headers)
            return _extract_smartsheet_dataset(
                payload,
                source_label=f"tencent_docs:{file_id}:{target_sheet}",
                source_url=source_url,
            )

        url = (
            f"{api_base}/sheet/v2/files/{urllib.parse.quote(file_id, safe='')}"
            f"/sheets/{urllib.parse.quote(target_sheet, safe='')}/values"
        )
        payload = _http_json_request(url, method="GET", headers=headers)
        data = _extract_data_dict(payload)
        raw_values = data.get("values") or data.get("rows") or []
        if not isinstance(raw_values, list) or not raw_values:
            return TabularDataset(
                headers=[],
                rows=[],
                source_label=f"tencent_docs:{file_id}:{target_sheet}",
                source_url=source_url,
                raw_payload=payload,
            )

        table_headers = [str(c).strip() for c in raw_values[0]]
        width = len(table_headers)
        table_rows: List[List[Any]] = []
        for row in raw_values[1:]:
            if isinstance(row, list):
                table_rows.append(row[:width] + [""] * max(0, width - len(row)))
        return TabularDataset(
            headers=table_headers,
            rows=table_rows,
            source_label=f"tencent_docs:{file_id}:{target_sheet}",
            source_url=source_url,
            raw_payload=payload,
        )
