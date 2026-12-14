# -*- coding: utf-8 -*-
"""
Biobank 在线文档连接器插件管理器 (ConnectorPluginManager)。

职责：
- 管理 4 个内置连接器与外部扩展连接器（落盘于 `storage/biobank/plugins/<plugin_id>/`）；
- 将插件启停状态与安装元信息持久化至 `strain.db` 的 `sys_config['biobank_plugins']`；
- 支持安全本地 ZIP 导入（`safe_extract_zip`）、远端 HTTPS 清单拉取与 SHA-256 强校验安装、
  白名单受控依赖安装（`uv` / `pip`，无 `shell=True`）。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple, Type, Union

from src.core.http_guard import build_safe_request, safe_urlopen, validate_http_url
from src.utils.archive_guard import safe_extract_zip

from .base import BaseDocConnector, ConfigFieldSchema, ConnectorManifest, SourceKind
from .clipboard_tabular import ClipboardTabularConnector
from .feishu_bitable import FeishuBitableConnector
from .local_file_sync import LocalFileSyncConnector
from .tencent_docs import TencentDocsConnector
from .tencent_docs_browser import TencentDocsBrowserConnector

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[5]
DEFAULT_DB_PATH = _PROJECT_ROOT / "database" / "strain.db"
DEFAULT_PLUGINS_DIR = _PROJECT_ROOT / "storage" / "biobank" / "plugins"

_PLUGIN_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{2,48}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_PIP_SPEC_RE = re.compile(r"^[A-Za-z0-9_.\-\[\]]+(?:[<>=!~]=?[A-Za-z0-9_.\-]+)?$")
_PKG_BASE_RE = re.compile(r"^([A-Za-z0-9_.\-]+)")
_ENTRYPOINT_RE = re.compile(r"^[A-Za-z0-9_./\\-]+\.py:[A-Za-z_][A-Za-z0-9_]*$")

DEFAULT_DEPENDENCY_WHITELIST: frozenset[str] = frozenset({"openpyxl", "pandas", "xlrd", "httpx"})

_BUILTIN_CONNECTOR_CLASSES: Dict[str, Type[BaseDocConnector]] = {
    "local_file_sync": LocalFileSyncConnector,
    "clipboard_tabular": ClipboardTabularConnector,
    "tencent_docs_browser": TencentDocsBrowserConnector,
    "tencent_docs_openapi": TencentDocsConnector,
    "feishu_bitable": FeishuBitableConnector,
}


def _check_dependencies(deps: List[str]) -> List[str]:
    missing: List[str] = []
    for spec in deps:
        match = _PKG_BASE_RE.match(str(spec or "").strip())
        if not match:
            continue
        pkg = match.group(1).replace("-", "_")
        if importlib.util.find_spec(pkg) is None and importlib.util.find_spec(match.group(1)) is None:
            missing.append(spec)
    return missing


def _parse_manifest_dict(raw: Dict[str, Any], source_kind: SourceKind) -> ConnectorManifest:
    schema_items: List[ConfigFieldSchema] = []
    for item in raw.get("config_schema") or []:
        if isinstance(item, dict):
            schema_items.append(ConfigFieldSchema(**item))

    auth_raw = str(raw.get("auth_type") or "none")
    auth_type = auth_raw if auth_raw in {"none", "oauth2", "app_secret", "local"} else "none"
    return ConnectorManifest(
        plugin_id=str(raw["plugin_id"]),
        name=str(raw["name"]),
        version=str(raw["version"]),
        description=str(raw.get("description") or ""),
        category=str(raw.get("category") or "document"),
        auth_type=auth_type,  # type: ignore[arg-type]
        capabilities=[str(c) for c in (raw.get("capabilities") or [])],
        config_schema=schema_items,
        optional_dependencies=[str(d) for d in (raw.get("optional_dependencies") or [])],
        source_kind=source_kind,
    )


def _locate_package_root(extract_dir: Path) -> Path:
    direct_manifest = extract_dir / "manifest.json"
    if direct_manifest.is_file():
        return extract_dir
    subdirs = [p for p in extract_dir.iterdir() if p.is_dir()]
    if len(subdirs) == 1 and (subdirs[0] / "manifest.json").is_file():
        return subdirs[0]
    raise ValueError("插件压缩包缺少合法的 manifest.json")


def _validate_manifest_and_entrypoint(pkg_root: Path) -> Tuple[Dict[str, Any], str]:
    manifest_file = pkg_root / "manifest.json"
    try:
        raw = json.loads(manifest_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"读取 manifest.json 失败: {exc}") from exc

    if not isinstance(raw, dict):
        raise ValueError("manifest.json 必须为 JSON 对象")

    plugin_id = str(raw.get("plugin_id") or "").strip()
    if not _PLUGIN_ID_RE.match(plugin_id):
        raise ValueError(f"非法 plugin_id: {plugin_id!r}，必须匹配 ^[a-z][a-z0-9_-]{{2,48}}$")
    if plugin_id in _BUILTIN_CONNECTOR_CLASSES:
        raise ValueError(f"plugin_id 与内置插件冲突: {plugin_id}")

    for required_field in ("name", "version", "entrypoint"):
        if not str(raw.get(required_field) or "").strip():
            raise ValueError(f"manifest.json 缺少必填字段: {required_field}")

    entrypoint = str(raw["entrypoint"]).strip()
    if not _ENTRYPOINT_RE.match(entrypoint):
        raise ValueError(f"非法 entrypoint 格式: {entrypoint!r}")

    mod_rel, _cls_name = entrypoint.split(":", 1)
    mod_path = (pkg_root / mod_rel).resolve()
    try:
        mod_path.relative_to(pkg_root.resolve())
    except ValueError as exc:
        raise ValueError(f"entrypoint 路径越界: {entrypoint}") from exc
    if not mod_path.is_file():
        raise ValueError(f"entrypoint 目标模块不存在: {mod_rel}")

    return raw, plugin_id


class ConnectorPluginManager:
    """Biobank 连接器插件注册、安装、校验与生命周期管理器。"""

    def __init__(
        self,
        db_path: Optional[Union[str, Path]] = None,
        plugins_dir: Optional[Union[str, Path]] = None,
        dependency_whitelist: Optional[Iterable[str]] = None,
    ) -> None:
        from ....db_paths import resolve_default_db_path, resolve_storage_subdir

        self.db_path = Path(db_path) if db_path is not None else resolve_default_db_path()
        self.plugins_dir = (
            Path(plugins_dir) if plugins_dir is not None else resolve_storage_subdir("biobank", "plugins")
        )
        self.dependency_whitelist: Set[str] = {
            item.lower() for item in (dependency_whitelist or DEFAULT_DEPENDENCY_WHITELIST)
        }

    def _connect_db(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sys_config (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at TEXT
            )
            """
        )
        return conn

    def _load_plugin_state(self) -> Dict[str, Any]:
        conn = self._connect_db()
        try:
            row = conn.execute("SELECT value FROM sys_config WHERE key = 'biobank_plugins'").fetchone()
            if row and row["value"]:
                try:
                    parsed = json.loads(row["value"])
                    if isinstance(parsed, dict):
                        return {
                            "enabled": dict(parsed.get("enabled") or {}),
                            "installed_meta": dict(parsed.get("installed_meta") or {}),
                        }
                except json.JSONDecodeError as exc:
                    logger.warning("解析 sys_config[biobank_plugins] 失败，重置空状态: %s", exc)
            return {"enabled": {}, "installed_meta": {}}
        finally:
            conn.close()

    def _save_plugin_state(self, state: Dict[str, Any]) -> None:
        conn = self._connect_db()
        try:
            now = datetime.now().isoformat()
            conn.execute(
                "INSERT OR REPLACE INTO sys_config (key, value, updated_at) VALUES (?, ?, ?)",
                ("biobank_plugins", json.dumps(state, ensure_ascii=False), now),
            )
            conn.commit()
        finally:
            conn.close()

    def _iter_external_manifests(self) -> List[Tuple[Path, Dict[str, Any]]]:
        if not self.plugins_dir.is_dir():
            return []
        found: List[Tuple[Path, Dict[str, Any]]] = []
        for subdir in sorted(self.plugins_dir.iterdir(), key=lambda p: p.name.lower()):
            if not subdir.is_dir():
                continue
            mf = subdir / "manifest.json"
            if not mf.is_file():
                continue
            try:
                raw = json.loads(mf.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw.get("plugin_id"):
                    found.append((subdir, raw))
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("读取外部插件清单失败 (%s): %s", mf, exc)
        return found

    def list_plugins(self) -> List[Dict[str, Any]]:
        """返回内置与外部已安装连接器插件的完整元信息及状态。"""
        state = self._load_plugin_state()
        enabled_map: Dict[str, bool] = state.get("enabled", {})
        installed_meta: Dict[str, Dict[str, Any]] = state.get("installed_meta", {})

        items: List[Dict[str, Any]] = []
        for plugin_id, cls in _BUILTIN_CONNECTOR_CLASSES.items():
            manifest = cls().manifest
            missing_deps = _check_dependencies(manifest.optional_dependencies)
            items.append(
                {
                    "plugin_id": plugin_id,
                    "manifest": manifest.model_dump(),
                    "enabled": bool(enabled_map.get(plugin_id, True)),
                    "installed": True,
                    "builtin": True,
                    "missing_dependencies": missing_deps,
                    "source_kind": "builtin",
                }
            )

        for _subdir, raw in self._iter_external_manifests():
            plugin_id = str(raw["plugin_id"])
            meta = installed_meta.get(plugin_id, {})
            src_kind_raw = str(meta.get("source_kind") or raw.get("source_kind") or "local_zip")
            src_kind: SourceKind = src_kind_raw if src_kind_raw in {"local_zip", "remote_url"} else "local_zip"  # type: ignore[assignment]
            manifest = _parse_manifest_dict(raw, source_kind=src_kind)
            missing_deps = _check_dependencies(manifest.optional_dependencies)
            items.append(
                {
                    "plugin_id": plugin_id,
                    "manifest": manifest.model_dump(),
                    "enabled": bool(enabled_map.get(plugin_id, False)),
                    "installed": True,
                    "builtin": False,
                    "missing_dependencies": missing_deps,
                    "source_kind": src_kind,
                    "entrypoint": str(raw.get("entrypoint") or ""),
                }
            )
        return items

    def _find_plugin_entry(self, plugin_id: str) -> Dict[str, Any]:
        for item in self.list_plugins():
            if item["plugin_id"] == plugin_id:
                return item
        raise KeyError(f"未找到插件: {plugin_id}")

    def toggle_plugin(self, plugin_id: str, enabled: bool) -> Dict[str, Any]:
        """启用或停用指定插件并持久化至 sys_config。"""
        self._find_plugin_entry(plugin_id)
        state = self._load_plugin_state()
        state["enabled"][plugin_id] = bool(enabled)
        self._save_plugin_state(state)
        return self._find_plugin_entry(plugin_id)

    def install_local_zip(
        self,
        zip_bytes_or_path: Union[bytes, bytearray, str, Path],
        *,
        source_kind: SourceKind = "local_zip",
    ) -> Dict[str, Any]:
        """从本地 ZIP 文件或字节流安全安装插件（默认置为未启用状态）。"""
        tmp_zip_path: Optional[Path] = None
        if isinstance(zip_bytes_or_path, (bytes, bytearray)):
            fd, raw_name = tempfile.mkstemp(suffix=".zip")
            tmp_zip_path = Path(raw_name)
            with open(fd, "wb") as fh:
                fh.write(bytes(zip_bytes_or_path))
            zip_file_path = tmp_zip_path
        else:
            zip_file_path = Path(zip_bytes_or_path).expanduser().resolve()
            if not zip_file_path.is_file():
                raise FileNotFoundError(f"插件 ZIP 文件不存在: {zip_file_path}")

        try:
            with tempfile.TemporaryDirectory() as tmp_dir_str:
                extract_dir = Path(tmp_dir_str)
                safe_extract_zip(zip_file_path, extract_dir)
                pkg_root = _locate_package_root(extract_dir)
                raw_manifest, plugin_id = _validate_manifest_and_entrypoint(pkg_root)

                self.plugins_dir.mkdir(parents=True, exist_ok=True)
                dest_dir = (self.plugins_dir / plugin_id).resolve()
                dest_dir.relative_to(self.plugins_dir.resolve())
                if dest_dir.exists():
                    shutil.rmtree(dest_dir)
                shutil.copytree(pkg_root, dest_dir)

                state = self._load_plugin_state()
                state["enabled"][plugin_id] = False
                state["installed_meta"][plugin_id] = {
                    "source_kind": source_kind,
                    "installed_at": datetime.now().isoformat(),
                    "version": str(raw_manifest.get("version") or ""),
                }
                self._save_plugin_state(state)
                return self._find_plugin_entry(plugin_id)
        finally:
            if tmp_zip_path is not None and tmp_zip_path.exists():
                tmp_zip_path.unlink(missing_ok=True)

    def fetch_remote_catalog(self, catalog_url: str) -> Dict[str, Any]:
        """拉取远端 HTTPS 插件仓库目录 JSON（强制 https:// 协议）。"""
        safe_url = validate_http_url(catalog_url, allowed_schemes=("https",))
        req = build_safe_request(safe_url, allowed_schemes=("https",))
        with safe_urlopen(req, timeout=20.0, allowed_schemes=("https",)) as resp:
            raw = resp.read()
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        parsed = json.loads(text) if text.strip() else {}
        if not isinstance(parsed, dict) or not isinstance(parsed.get("plugins"), list):
            raise ValueError("远程插件清单格式无效，缺少 plugins 数组")
        return parsed

    def install_remote_plugin(self, catalog_url: str, plugin_id: str) -> Dict[str, Any]:
        """从远端 HTTPS 清单下载插件 ZIP，严格校验 SHA-256 后安全解包落盘。"""
        catalog = self.fetch_remote_catalog(catalog_url)
        target_entry: Optional[Dict[str, Any]] = None
        for item in catalog["plugins"]:
            if isinstance(item, dict) and str(item.get("plugin_id") or "") == plugin_id:
                target_entry = item
                break
        if target_entry is None:
            raise KeyError(f"远程清单中未找到插件: {plugin_id}")

        download_url = validate_http_url(
            str(target_entry.get("download_url") or ""),
            allowed_schemes=("https",),
        )
        expected_sha256 = str(target_entry.get("sha256") or "").strip().lower()
        if not _SHA256_RE.match(expected_sha256):
            raise ValueError(f"远程插件 {plugin_id} 缺少合法的 sha256 摘要声明")

        fd, raw_tmp = tempfile.mkstemp(suffix=".zip")
        tmp_zip = Path(raw_tmp)
        hasher = hashlib.sha256()
        try:
            req = build_safe_request(download_url, allowed_schemes=("https",))
            with safe_urlopen(req, timeout=60.0, allowed_schemes=("https",)) as resp, open(fd, "wb") as fh:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    hasher.update(chunk)
                    fh.write(chunk)

            actual_sha256 = hasher.hexdigest().lower()
            if actual_sha256 != expected_sha256:
                raise ValueError(
                    f"远程插件 SHA-256 校验失败: 期望 {expected_sha256}，实际 {actual_sha256}"
                )
            return self.install_local_zip(tmp_zip, source_kind="remote_url")
        finally:
            if tmp_zip.exists():
                tmp_zip.unlink(missing_ok=True)

    def uninstall_plugin(self, plugin_id: str) -> bool:
        """卸载外部插件并清理磁盘目录与状态（禁止卸载内置插件）。"""
        if plugin_id in _BUILTIN_CONNECTOR_CLASSES:
            raise ValueError(f"内置插件不允许卸载: {plugin_id}")
        target_dir = (self.plugins_dir / plugin_id).resolve()
        target_dir.relative_to(self.plugins_dir.resolve())
        existed = target_dir.exists()
        if existed:
            shutil.rmtree(target_dir)

        state = self._load_plugin_state()
        had_state = plugin_id in state["enabled"] or plugin_id in state["installed_meta"]
        state["enabled"].pop(plugin_id, None)
        state["installed_meta"].pop(plugin_id, None)
        self._save_plugin_state(state)
        return existed or had_state

    def install_plugin_dependencies(self, plugin_id: str) -> Dict[str, Any]:
        """按白名单与包名正则安全安装指定插件声明的可选依赖。"""
        entry = self._find_plugin_entry(plugin_id)
        deps: List[str] = list(entry["manifest"].get("optional_dependencies") or [])
        if not deps:
            return {"ok": True, "installed": [], "message": "该插件无额外可选依赖需要安装"}

        validated_specs: List[str] = []
        for raw_spec in deps:
            spec = str(raw_spec or "").strip()
            if not _PIP_SPEC_RE.match(spec):
                raise ValueError(f"依赖包名格式非法，已拒绝安装: {spec!r}")
            base_match = _PKG_BASE_RE.match(spec)
            base_name = base_match.group(1).lower() if base_match else ""
            if base_name not in self.dependency_whitelist:
                raise ValueError(f"依赖 {base_name!r} 不在安全安装白名单内")
            validated_specs.append(spec)

        uv_bin = shutil.which("uv")
        if uv_bin:
            cmd = [uv_bin, "pip", "install", *validated_specs]
        else:
            cmd = [sys.executable, "-m", "pip", "install", *validated_specs]

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
            check=False,
            creationflags=creationflags,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"依赖安装失败 (rc={proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}")

        return {
            "ok": True,
            "installed": validated_specs,
            "installer": "uv" if uv_bin else "pip",
            "stdout": proc.stdout.strip(),
        }

    def get_connector_instance(self, plugin_id: str) -> BaseDocConnector:
        """校验插件已安装且已启用，返回 BaseDocConnector 实例。"""
        entry = self._find_plugin_entry(plugin_id)
        if not entry["enabled"]:
            raise PermissionError(f"插件 {plugin_id} 当前处于停用状态，请先启用后再使用")

        if plugin_id in _BUILTIN_CONNECTOR_CLASSES:
            return _BUILTIN_CONNECTOR_CLASSES[plugin_id]()

        plugin_dir = (self.plugins_dir / plugin_id).resolve()
        plugin_dir.relative_to(self.plugins_dir.resolve())
        entrypoint = str(entry.get("entrypoint") or "").strip()
        if not _ENTRYPOINT_RE.match(entrypoint):
            raise ValueError(f"外部插件 {plugin_id} entrypoint 非法: {entrypoint!r}")

        mod_rel, cls_name = entrypoint.split(":", 1)
        mod_path = (plugin_dir / mod_rel).resolve()
        mod_path.relative_to(plugin_dir)
        if not mod_path.is_file():
            raise FileNotFoundError(f"外部插件模块不存在: {mod_path}")

        module_name = f"biobank_ext_plugin_{plugin_id}_{abs(hash(str(mod_path)))}"
        spec = importlib.util.spec_from_file_location(module_name, mod_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"无法为插件 {plugin_id} 创建模块加载器")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls = getattr(module, cls_name, None)
        if cls is None or not isinstance(cls, type) or not issubclass(cls, BaseDocConnector):
            raise TypeError(f"插件类 {cls_name} 未继承 BaseDocConnector")
        return cls()
