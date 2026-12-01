# -*- coding: utf-8 -*-
"""
Biobank 在线文档连接器密钥隔离存储 (BiobankSecretStore)。

职责：
- 将各连接器的 AppSecret / OAuth Token 等敏感凭据集中存储于独立 JSON 文件
  （默认 `<PROJECT_ROOT>/storage/biobank/.biobank_secrets.json`，已纳入 .gitignore 与 Electron 读取黑名单）；
- 与 SQLite 中 `biobank_connectors.config_json` 彻底隔离，对外接口仅返回掩码（`mask_secret`）。
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict, Optional, Union

from ..other_tools.secret_store import mask_secret

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_SECRET_STORE_PATH = _PROJECT_ROOT / "storage" / "biobank" / ".biobank_secrets.json"


class BiobankSecretStore:
    """线程安全的连接器密钥隔离存储，支持明文落盘与掩码脱敏输出。"""

    def __init__(self, store_path: Optional[Union[str, Path]] = None) -> None:
        self.store_path = Path(store_path) if store_path is not None else DEFAULT_SECRET_STORE_PATH
        self._lock = threading.Lock()

    def _read_all_unlocked(self) -> Dict[str, Dict[str, str]]:
        if not self.store_path.is_file():
            return {}
        try:
            raw_text = self.store_path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.warning("读取 Biobank 密钥文件失败 (%s): %s", self.store_path, exc)
            return {}
        if not raw_text.strip():
            return {}
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            logger.warning("解析 Biobank 密钥 JSON 失败 (%s): %s", self.store_path, exc)
            return {}
        if not isinstance(parsed, dict):
            return {}
        cleaned: Dict[str, Dict[str, str]] = {}
        for cid, bucket in parsed.items():
            if isinstance(cid, str) and isinstance(bucket, dict):
                cleaned[cid] = {
                    str(k): str(v)
                    for k, v in bucket.items()
                    if isinstance(k, str) and v is not None and str(v) != ""
                }
        return cleaned

    def _write_all_unlocked(self, payload: Dict[str, Dict[str, str]]) -> None:
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(payload, ensure_ascii=False, indent=2)
        tmp_path = self.store_path.with_suffix(".json.tmp")
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(serialized)
        os.replace(tmp_path, self.store_path)
        if os.name != "nt":
            try:
                os.chmod(self.store_path, 0o600)
            except OSError as exc:
                logger.debug("设置密钥文件权限 0600 失败 (%s): %s", self.store_path, exc)

    def set_secrets(
        self,
        connector_id: str,
        secret_dict: Dict[str, Any],
        *,
        merge: bool = True,
    ) -> None:
        """写入或合并更新指定连接器的密钥字段；传入空字符串则删除对应键。"""
        cid = str(connector_id or "").strip()
        if not cid:
            raise ValueError("connector_id 不能为空")

        with self._lock:
            all_data = self._read_all_unlocked()
            bucket: Dict[str, str] = dict(all_data.get(cid, {})) if merge else {}
            for raw_key, raw_val in (secret_dict or {}).items():
                key = str(raw_key or "").strip()
                if not key or raw_val is None:
                    continue
                val_str = str(raw_val).strip()
                if val_str:
                    bucket[key] = val_str
                else:
                    bucket.pop(key, None)

            if bucket:
                all_data[cid] = bucket
            else:
                all_data.pop(cid, None)
            self._write_all_unlocked(all_data)

    def get_secrets(self, connector_id: str) -> Dict[str, str]:
        """读取指定连接器的明文密钥字典（仅限服务端连接器内部调用）。"""
        cid = str(connector_id or "").strip()
        if not cid:
            return {}
        with self._lock:
            all_data = self._read_all_unlocked()
            return dict(all_data.get(cid, {}))

    def delete_secrets(self, connector_id: str) -> bool:
        """删除指定连接器的全部密钥条目。"""
        cid = str(connector_id or "").strip()
        if not cid:
            return False
        with self._lock:
            all_data = self._read_all_unlocked()
            if cid not in all_data:
                return False
            all_data.pop(cid, None)
            self._write_all_unlocked(all_data)
            return True

    def get_masked_secrets(self, connector_id: str) -> Dict[str, str]:
        """返回指定连接器的脱敏掩码字典（绝不回传明文）。"""
        secrets = self.get_secrets(connector_id)
        return {k: mask_secret(v) for k, v in secrets.items()}

    def has_secrets(self, connector_id: str) -> bool:
        """判断连接器是否已配置至少一项非空密钥。"""
        return bool(self.get_secrets(connector_id))
