# -*- coding: utf-8 -*-
"""
Biobank 在线/本地文档连接器插件子包。
"""

from .base import (
    BaseDocConnector,
    ConfigFieldSchema,
    ConnectionTestResult,
    ConnectorManifest,
    SheetMeta,
    TabularDataset,
)
from .clipboard_tabular import ClipboardTabularConnector
from .feishu_bitable import FeishuBitableConnector
from .local_file_sync import LocalFileSyncConnector
from .plugin_manager import ConnectorPluginManager
from .tencent_docs import TencentDocsConnector
from .tencent_docs_browser import TencentDocsBrowserConnector

__all__ = [
    "BaseDocConnector",
    "ClipboardTabularConnector",
    "ConfigFieldSchema",
    "ConnectionTestResult",
    "ConnectorManifest",
    "ConnectorPluginManager",
    "FeishuBitableConnector",
    "LocalFileSyncConnector",
    "SheetMeta",
    "TabularDataset",
    "TencentDocsBrowserConnector",
    "TencentDocsConnector",
]
