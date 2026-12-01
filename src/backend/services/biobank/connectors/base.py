# -*- coding: utf-8 -*-
"""
Biobank 在线文档连接器统一抽象协议与数据契约 (connectors/base.py)。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

FieldType = Literal["text", "password", "url", "path", "select", "boolean", "textarea"]
AuthType = Literal["none", "oauth2", "app_secret", "local"]
SourceKind = Literal["builtin", "local_zip", "remote_url"]


class ConfigFieldSchema(BaseModel):
    """连接器配置表单字段声明。"""

    key: str
    label: str
    field_type: FieldType = "text"
    required: bool = False
    advanced: bool = False
    placeholder: Optional[str] = None
    help_text: Optional[str] = None
    options: List[Dict[str, str]] = Field(default_factory=list)
    default: Any = None


class ConnectorManifest(BaseModel):
    """连接器插件元信息与能力清单。"""

    plugin_id: str
    name: str
    version: str
    description: str = ""
    category: str = "document"
    auth_type: AuthType = "none"
    capabilities: List[str] = Field(default_factory=list)
    config_schema: List[ConfigFieldSchema] = Field(default_factory=list)
    optional_dependencies: List[str] = Field(default_factory=list)
    source_kind: SourceKind = "builtin"


class SheetMeta(BaseModel):
    """在线文档或本地文件内单个工作表/数据表元信息。"""

    sheet_id: str
    title: str
    row_count: int = 0
    col_count: int = 0


class TabularDataset(BaseModel):
    """连接器拉取并初步规整后的二维表格数据集。"""

    headers: List[str] = Field(default_factory=list)
    rows: List[List[Any]] = Field(default_factory=list)
    source_label: str = ""
    source_url: Optional[str] = None
    fetched_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    raw_payload: Any = None


class ConnectionTestResult(BaseModel):
    """连接测试结果。"""

    ok: bool
    message: str
    details: Dict[str, Any] = Field(default_factory=dict)


class BaseDocConnector(ABC):
    """在线/本地文档连接器统一基类。"""

    @property
    @abstractmethod
    def manifest(self) -> ConnectorManifest:
        """返回插件声明元信息。"""

    @abstractmethod
    def test_connection(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
    ) -> ConnectionTestResult:
        """测试当前配置与凭据是否可正常访问数据源。"""

    @abstractmethod
    def list_sheets(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
    ) -> List[SheetMeta]:
        """枚举可用的工作表、数据表或目录文件。"""

    @abstractmethod
    def fetch_sheet(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        sheet_id: Optional[str] = None,
        **kwargs: Any,
    ) -> TabularDataset:
        """拉取指定工作表或文件数据为标准 TabularDataset。"""

    def build_auth_url(
        self,
        config: Dict[str, Any],
        state: Optional[str] = None,
    ) -> str:
        """生成 OAuth2 授权跳转 URL（仅 auth_type='oauth2' 插件覆写）。"""
        raise NotImplementedError(f"连接器 {self.manifest.plugin_id} 不支持 OAuth2 授权 URL")

    def exchange_oauth_code(
        self,
        config: Dict[str, Any],
        secrets: Dict[str, str],
        code: str,
    ) -> Dict[str, str]:
        """使用授权码换取 OAuth2 Token 字典（仅 auth_type='oauth2' 插件覆写）。"""
        raise NotImplementedError(f"连接器 {self.manifest.plugin_id} 不支持 OAuth2 授权码换取")

    def secret_field_keys(self) -> List[str]:
        """提取 manifest 中声明为 password 类型的敏感字段键名。"""
        return [
            field.key
            for field in self.manifest.config_schema
            if field.field_type == "password"
        ]
