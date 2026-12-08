# -*- coding: utf-8 -*-
"""
设置页云端数据库配置、隔离密钥存储与只读连通性诊断服务。

职责边界：
- 仅管理各预设云库槽位（如 viral、bacterial、auth）的连接参数、连接池策略与只读探活；
- 密码独立存放于 `<PROJECT_ROOT>/storage/cloud_db/.cloud_db_secrets.json`，普通配置与对外返回严格脱敏；
- 不涉及任何云库业务表结构创建或数据同步逻辑。
"""

from __future__ import annotations

import importlib.util
import ipaddress
import json
import logging
import os
import socket
import threading
import time
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from src.backend.services.other_tools.secret_store import mask_secret
from src.utils.config_manager import get_config_manager

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CLOUD_DB_SECRET_PATH = _PROJECT_ROOT / "storage" / "cloud_db" / ".cloud_db_secrets.json"
SECRET_STORE_REL_PATH = "storage/cloud_db/.cloud_db_secrets.json"

ALLOWED_PROVIDERS = ("tidb_cloud", "mysql")
ALLOWED_SSL_MODES = ("verify_identity", "verify_ca", "tls_no_verify", "disabled")
PROFILE_ORDER = ("viral", "bacterial", "auth")

DEFAULT_PROFILE_SPECS: Dict[str, Dict[str, Any]] = {
    "viral": {
        "profile_id": "viral",
        "display_name": "病毒云数据库",
        "suggested_database": "biobank_viral",
        "provider": "tidb_cloud",
        "default_port": 4000,
    },
    "bacterial": {
        "profile_id": "bacterial",
        "display_name": "细菌云数据库",
        "suggested_database": "biobank_bacterial",
        "provider": "tidb_cloud",
        "default_port": 4000,
    },
    "auth": {
        "profile_id": "auth",
        "display_name": "用户服务云数据库",
        "suggested_database": "biobank_auth",
        "provider": "tidb_cloud",
        "default_port": 4000,
    },
}

_INT_BOUNDS: Dict[str, Tuple[int, int, int]] = {
    "connect_timeout_sec": (15, 3, 120),
    "read_timeout_sec": (30, 5, 300),
    "write_timeout_sec": (30, 5, 300),
    "pool_size": (3, 1, 20),
    "max_overflow": (5, 0, 30),
    "pool_recycle_sec": (270, 60, 7200),
    "retry_count": (3, 0, 10),
}

_FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")


def _now_str() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _clamp_int(raw_val: Any, default_val: int, min_val: int, max_val: int) -> int:
    if raw_val is None or raw_val == "":
        return default_val
    try:
        parsed = int(raw_val)
    except (TypeError, ValueError):
        return default_val
    return max(min_val, min(max_val, parsed))


def _load_pymysql_module() -> Optional[Any]:
    """延迟加载 PyMySQL；缺失时返回 None 而非抛出未捕获导入异常。"""
    import sys

    if "pymysql" in sys.modules:
        return sys.modules["pymysql"]
    if importlib.util.find_spec("pymysql") is None:
        return None
    import pymysql  # type: ignore[import-untyped]

    return pymysql


def is_driver_available() -> bool:
    """检查当前 Python 环境是否已安装 PyMySQL 驱动。"""
    import sys

    if "pymysql" in sys.modules:
        return True
    try:
        return importlib.util.find_spec("pymysql") is not None
    except (ImportError, ValueError, AttributeError):
        return False


def _resolve_ca_path(custom_ca_path: str) -> str:
    cleaned = custom_ca_path.strip()
    if cleaned:
        return cleaned
    try:
        import certifi

        return str(certifi.where())
    except Exception as exc:
        logger.debug("加载 certifi CA 路径失败，回退系统证书库: %s", exc)
        return ""


def _resolve_network_ips(host: str, port: int) -> Tuple[List[str], bool, Optional[str]]:
    """解析主机 DNS 并判断是否存在 TUN/Fake-IP 代理地址。"""
    try:
        addr_infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        ips = sorted({str(info[4][0]) for info in addr_infos if info and info[4]})
    except OSError as exc:
        return [], False, f"{type(exc).__name__}: {exc}"

    is_fake = False
    for raw_ip in ips:
        try:
            addr = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        if addr in _FAKE_IP_NETWORK or addr.is_loopback:
            is_fake = True
            break
    return ips, is_fake, None


def _build_ssl_kwargs(ssl_mode: str, custom_ca_path: str) -> Dict[str, Any]:
    if ssl_mode == "disabled":
        return {}
    ca_path = _resolve_ca_path(custom_ca_path)
    ssl_dict: Dict[str, Any] = {"ca": ca_path} if ca_path else {}
    if ssl_mode == "verify_identity":
        return {"ssl": ssl_dict, "ssl_verify_cert": True, "ssl_verify_identity": True}
    if ssl_mode == "verify_ca":
        return {"ssl": ssl_dict, "ssl_verify_cert": True, "ssl_verify_identity": False}
    return {"ssl": ssl_dict, "ssl_verify_cert": False, "ssl_verify_identity": False}


class CloudDbSecretStore:
    """线程安全的云端数据库密码隔离存储。"""

    def __init__(self, store_path: Optional[Union[str, Path]] = None) -> None:
        self.store_path = (
            Path(store_path) if store_path is not None else DEFAULT_CLOUD_DB_SECRET_PATH
        )
        self._lock = threading.Lock()

    def _read_all_unlocked(self) -> Dict[str, str]:
        if not self.store_path.is_file():
            return {}
        try:
            raw_text = self.store_path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.warning("读取云端数据库密钥文件失败 (%s): %s", self.store_path, exc)
            return {}
        if not raw_text.strip():
            return {}
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            logger.warning("解析云端数据库密钥 JSON 失败 (%s): %s", self.store_path, exc)
            return {}
        if not isinstance(parsed, dict):
            return {}
        cleaned: Dict[str, str] = {}
        for key, val in parsed.items():
            if isinstance(key, str) and val is not None and str(val) != "":
                cleaned[key] = str(val)
        return cleaned

    def _write_all_unlocked(self, payload: Dict[str, str]) -> None:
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
                logger.debug("设置云端数据库密钥文件权限失败 (%s): %s", self.store_path, exc)

    def get_password(self, profile_id: str) -> str:
        pid = str(profile_id or "").strip()
        if not pid:
            return ""
        with self._lock:
            return self._read_all_unlocked().get(pid, "")

    def set_password(self, profile_id: str, password: str) -> None:
        pid = str(profile_id or "").strip()
        if not pid:
            raise ValueError("profile_id 不能为空")
        secret_val = str(password or "")
        with self._lock:
            data = self._read_all_unlocked()
            if secret_val:
                data[pid] = secret_val
            else:
                data.pop(pid, None)
            self._write_all_unlocked(data)

    def delete_password(self, profile_id: str) -> bool:
        pid = str(profile_id or "").strip()
        if not pid:
            return False
        with self._lock:
            data = self._read_all_unlocked()
            if pid not in data:
                return False
            data.pop(pid, None)
            self._write_all_unlocked(data)
            return True

    def get_masked_password(self, profile_id: str) -> str:
        return mask_secret(self.get_password(profile_id))


class CloudDbConfigService:
    """云端数据库连接配置读取、校验持久化与只读探活服务。"""

    def __init__(
        self,
        config_path: Optional[Union[str, Path]] = None,
        secret_store_path: Optional[Union[str, Path]] = None,
    ) -> None:
        self._config_path = Path(config_path) if config_path is not None else None
        self._secret_store = CloudDbSecretStore(secret_store_path)
        self._lock = threading.Lock()

    def _validate_profile_id(self, profile_id: str) -> str:
        pid = str(profile_id or "").strip().lower()
        if pid not in DEFAULT_PROFILE_SPECS:
            raise ValueError(f"不支持的云端数据库槽位 profile_id: {profile_id}")
        return pid

    def _read_config_section_unlocked(self) -> Dict[str, Dict[str, Any]]:
        if self._config_path is None:
            raw = get_config_manager().get_config_value("cloud_databases", {})
        elif not self._config_path.is_file():
            raw = {}
        else:
            try:
                parsed = json.loads(self._config_path.read_text(encoding="utf-8"))
                raw = parsed.get("cloud_databases", {}) if isinstance(parsed, dict) else {}
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("读取独立云端数据库配置文件失败 (%s): %s", self._config_path, exc)
                raw = {}
        if not isinstance(raw, dict):
            return {}
        return {
            str(k): deepcopy(v)
            for k, v in raw.items()
            if isinstance(k, str) and isinstance(v, dict)
        }

    def _write_config_section_unlocked(self, section: Dict[str, Dict[str, Any]]) -> None:
        clean_section = deepcopy(section)
        if self._config_path is None:
            get_config_manager().set_config_value("cloud_databases", clean_section)
            return

        root_data: Dict[str, Any] = {}
        if self._config_path.is_file():
            try:
                parsed = json.loads(self._config_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    root_data = parsed
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("读取旧配置文件失败 (%s): %s", self._config_path, exc)
        root_data["cloud_databases"] = clean_section
        self._config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self._config_path.with_suffix(".json.tmp")
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(root_data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp_path, self._config_path)

    def _build_default_entry(self, profile_id: str) -> Dict[str, Any]:
        spec = DEFAULT_PROFILE_SPECS[profile_id]
        entry: Dict[str, Any] = {
            "enabled": False,
            "provider": spec["provider"],
            "host": "",
            "port": spec["default_port"],
            "database": "",
            "username": "",
            "ssl_mode": "verify_identity",
            "ssl_ca_path": "",
            "pool_pre_ping": True,
            "note": "",
            "updated_at": "",
            "last_test": None,
        }
        for field_name, (default_val, _, _) in _INT_BOUNDS.items():
            entry[field_name] = default_val
        return entry

    def _normalize_entry(
        self,
        profile_id: str,
        base: Dict[str, Any],
        patch: Optional[Dict[str, Any]] = None,
        *,
        strict: bool = False,
    ) -> Dict[str, Any]:
        merged = self._build_default_entry(profile_id)
        for key, val in base.items():
            if key != "password":
                merged[key] = val
        if patch:
            for key, val in patch.items():
                if key not in ("password", "clear_password") and val is not None:
                    merged[key] = val

        provider = str(merged.get("provider", "tidb_cloud")).strip()
        if provider not in ALLOWED_PROVIDERS:
            if strict:
                raise ValueError(f"不支持的数据库类型 provider: {provider}")
            provider = "tidb_cloud"
        merged["provider"] = provider

        ssl_mode = str(merged.get("ssl_mode", "verify_identity")).strip()
        if ssl_mode not in ALLOWED_SSL_MODES:
            if strict:
                raise ValueError(f"不支持的 TLS 模式 ssl_mode: {ssl_mode}")
            ssl_mode = "verify_identity"
        merged["ssl_mode"] = ssl_mode

        try:
            port = int(merged.get("port", DEFAULT_PROFILE_SPECS[profile_id]["default_port"]))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"无效的端口号 port: {merged.get('port')}") from exc
        if port < 1 or port > 65535:
            if strict:
                raise ValueError(f"端口号超出有效范围 (1-65535): port={port}")
            port = DEFAULT_PROFILE_SPECS[profile_id]["default_port"]
        merged["port"] = port

        merged["enabled"] = bool(merged.get("enabled", False))
        merged["pool_pre_ping"] = bool(merged.get("pool_pre_ping", True))
        for str_key in ("host", "database", "username", "ssl_ca_path", "note", "updated_at"):
            merged[str_key] = str(merged.get(str_key) or "").strip()

        for int_key, (default_val, min_val, max_val) in _INT_BOUNDS.items():
            merged[int_key] = _clamp_int(merged.get(int_key), default_val, min_val, max_val)

        return merged

    def _to_public_profile(self, profile_id: str, stored_entry: Dict[str, Any]) -> Dict[str, Any]:
        spec = DEFAULT_PROFILE_SPECS[profile_id]
        normalized = self._normalize_entry(profile_id, stored_entry)
        password_val = self._secret_store.get_password(profile_id)
        return {
            "profile_id": profile_id,
            "display_name": spec["display_name"],
            "suggested_database": spec["suggested_database"],
            "enabled": normalized["enabled"],
            "provider": normalized["provider"],
            "host": normalized["host"],
            "port": normalized["port"],
            "database": normalized["database"],
            "username": normalized["username"],
            "has_password": bool(password_val),
            "password_masked": mask_secret(password_val),
            "ssl_mode": normalized["ssl_mode"],
            "ssl_ca_path": normalized["ssl_ca_path"],
            "connect_timeout_sec": normalized["connect_timeout_sec"],
            "read_timeout_sec": normalized["read_timeout_sec"],
            "write_timeout_sec": normalized["write_timeout_sec"],
            "pool_size": normalized["pool_size"],
            "max_overflow": normalized["max_overflow"],
            "pool_recycle_sec": normalized["pool_recycle_sec"],
            "pool_pre_ping": normalized["pool_pre_ping"],
            "retry_count": normalized["retry_count"],
            "note": normalized["note"],
            "updated_at": normalized["updated_at"],
            "last_test": deepcopy(normalized.get("last_test")),
        }

    def list_profiles(self) -> Dict[str, Any]:
        with self._lock:
            section = self._read_config_section_unlocked()
            profiles = [
                self._to_public_profile(pid, section.get(pid, {})) for pid in PROFILE_ORDER
            ]
        return {
            "success": True,
            "driver_available": is_driver_available(),
            "driver_name": "PyMySQL",
            "secret_store_rel": SECRET_STORE_REL_PATH,
            "profiles": profiles,
        }

    def save_profile(self, profile_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        pid = self._validate_profile_id(profile_id)
        data = dict(payload or {})
        raw_password = data.get("password")
        clear_password = bool(data.get("clear_password", False))

        with self._lock:
            section = self._read_config_section_unlocked()
            current = section.get(pid, {})
            updated = self._normalize_entry(pid, current, data, strict=True)
            updated["updated_at"] = _now_str()
            section[pid] = updated
            self._write_config_section_unlocked(section)

        if clear_password:
            self._secret_store.delete_password(pid)
        elif raw_password is not None and str(raw_password) != "":
            self._secret_store.set_password(pid, str(raw_password))

        return {
            "success": True,
            "profile": self._to_public_profile(pid, updated),
        }

    def clear_password(self, profile_id: str) -> Dict[str, Any]:
        pid = self._validate_profile_id(profile_id)
        self._secret_store.delete_password(pid)
        with self._lock:
            section = self._read_config_section_unlocked()
            stored = section.get(pid, {})
        return {
            "success": True,
            "profile": self._to_public_profile(pid, stored),
        }

    def _save_last_test(self, profile_id: str, summary: Dict[str, Any]) -> None:
        with self._lock:
            section = self._read_config_section_unlocked()
            entry = self._normalize_entry(profile_id, section.get(profile_id, {}))
            entry["last_test"] = deepcopy(summary)
            section[profile_id] = entry
            self._write_config_section_unlocked(section)

    def _resolve_effective_probe_params(
        self,
        profile_id: str,
        override_payload: Optional[Dict[str, Any]],
    ) -> Tuple[Dict[str, Any], str]:
        with self._lock:
            section = self._read_config_section_unlocked()
            base = section.get(profile_id, {})

        override = dict(override_payload or {})
        effective = self._normalize_entry(profile_id, base, override, strict=True)
        override_pw = override.get("password")
        if override_pw is not None and str(override_pw) != "":
            effective_pw = str(override_pw)
        elif override.get("clear_password"):
            effective_pw = ""
        else:
            effective_pw = self._secret_store.get_password(profile_id)
        return effective, effective_pw

    def _build_probe_failure(
        self,
        profile_id: str,
        error_code: str,
        error_message: str,
        *,
        resolved_ips: Optional[List[str]] = None,
        is_fake_ip: bool = False,
        persist: bool = True,
    ) -> Dict[str, Any]:
        tested_at = _now_str()
        result: Dict[str, Any] = {
            "success": False,
            "ok": False,
            "profile_id": profile_id,
            "error_code": error_code,
            "error": error_message,
            "resolved_ips": resolved_ips or [],
            "is_fake_ip": is_fake_ip,
            "tested_at": tested_at,
        }
        if persist:
            self._save_last_test(profile_id, result)
        return result

    def _execute_readonly_probe(
        self,
        pymysql_mod: Any,
        effective: Dict[str, Any],
        password: str,
    ) -> Dict[str, Any]:
        connect_kwargs: Dict[str, Any] = {
            "host": effective["host"],
            "port": effective["port"],
            "user": effective["username"],
            "password": password,
            "database": effective["database"],
            "connect_timeout": effective["connect_timeout_sec"],
            "read_timeout": effective["read_timeout_sec"],
            "write_timeout": effective["write_timeout_sec"],
            "charset": "utf8mb4",
            "autocommit": True,
            **_build_ssl_kwargs(effective["ssl_mode"], effective["ssl_ca_path"]),
        }

        t_conn = time.perf_counter()
        conn = pymysql_mod.connect(**connect_kwargs)
        connect_ms = round((time.perf_counter() - t_conn) * 1000.0, 2)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT VERSION(), CURRENT_USER(), DATABASE()")
                meta_row = cur.fetchone() or ("", "", "")
                ssl_version = self._fetch_single_status(cur, "SHOW STATUS LIKE %s", "Ssl_version")
                ssl_cipher = self._fetch_single_status(cur, "SHOW STATUS LIKE %s", "Ssl_cipher")
                wait_timeout = self._fetch_single_status(cur, "SHOW VARIABLES LIKE %s", "wait_timeout")

                t_query = time.perf_counter()
                cur.execute("SELECT 1")
                cur.fetchone()
                query_ms = round((time.perf_counter() - t_query) * 1000.0, 2)
        finally:
            conn.close()

        return {
            "connect_ms": connect_ms,
            "query_ms": query_ms,
            "server_version": str(meta_row[0] or ""),
            "current_user": str(meta_row[1] or ""),
            "current_database": str(meta_row[2] or ""),
            "ssl_version": ssl_version,
            "ssl_cipher": ssl_cipher,
            "wait_timeout": wait_timeout,
        }

    @staticmethod
    def _fetch_single_status(cursor: Any, sql: str, param: str) -> str:
        cursor.execute(sql, (param,))
        row = cursor.fetchone()
        if not row or len(row) < 2 or row[1] is None:
            return ""
        return str(row[1])

    def test_connection(
        self,
        profile_id: str,
        override_payload: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        pid = self._validate_profile_id(profile_id)
        effective, password = self._resolve_effective_probe_params(pid, override_payload)

        missing = [
            label
            for key, label in (("host", "主机地址"), ("database", "数据库名"), ("username", "用户名"))
            if not effective[key]
        ]
        if not password:
            missing.append("密码")
        if missing:
            return self._build_probe_failure(
                pid,
                "invalid_config",
                f"请先填写完整连接参数: {', '.join(missing)}",
                persist=False,
            )

        pymysql_mod = _load_pymysql_module()
        if pymysql_mod is None:
            return self._build_probe_failure(
                pid,
                "driver_missing",
                "缺少 PyMySQL 驱动，请运行环境自愈或安装 requirements.txt 中的 PyMySQL。",
                persist=False,
            )

        resolved_ips, is_fake_ip, dns_err = _resolve_network_ips(effective["host"], effective["port"])
        if dns_err:
            return self._build_probe_failure(
                pid,
                "dns_failed",
                f"DNS 解析失败: {dns_err}",
                resolved_ips=[],
                is_fake_ip=False,
            )

        try:
            metrics = self._execute_readonly_probe(pymysql_mod, effective, password)
        except Exception as exc:
            logger.warning("云端数据库 [%s] 连通性测试失败: %s", pid, exc)
            return self._build_probe_failure(
                pid,
                "connect_failed",
                f"{type(exc).__name__}: {exc}",
                resolved_ips=resolved_ips,
                is_fake_ip=is_fake_ip,
            )

        suggested = DEFAULT_PROFILE_SPECS[pid]["suggested_database"]
        warning = ""
        if effective["database"].lower() == "sys":
            warning = (
                f"当前连接的是系统库 sys，建议改为独立业务库（如 {suggested}），"
                "避免误操作影响系统元数据。"
            )

        tested_at = _now_str()
        result: Dict[str, Any] = {
            "success": True,
            "ok": True,
            "profile_id": pid,
            "resolved_ips": resolved_ips,
            "is_fake_ip": is_fake_ip,
            "warning": warning,
            "tested_at": tested_at,
            **metrics,
        }
        self._save_last_test(pid, result)
        result["last_test"] = deepcopy(result)
        return result


_CLOUD_DB_SERVICE_LOCK = threading.Lock()
_CLOUD_DB_SERVICE: Optional[CloudDbConfigService] = None


def get_cloud_db_config_service() -> CloudDbConfigService:
    """获取云端数据库配置服务全局单例。"""
    global _CLOUD_DB_SERVICE
    if _CLOUD_DB_SERVICE is not None:
        return _CLOUD_DB_SERVICE
    with _CLOUD_DB_SERVICE_LOCK:
        if _CLOUD_DB_SERVICE is None:
            _CLOUD_DB_SERVICE = CloudDbConfigService()
        return _CLOUD_DB_SERVICE
