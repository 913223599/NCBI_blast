# -*- coding: utf-8 -*-
"""
Biobank 连接器配置管理、ETL 归一化映射、差异预览与原子提交管线 (BiobankSyncPipeline)。

职责：
- `biobank_connectors` CRUD，新建/更新时自动剥离密码/Token 字段写入 `BiobankSecretStore`；
- 将 `TabularDataset` 归一化为 `strain_records` (`records` 表) 或 `matching_assays` (`phage_host_assays` 表)，
  支持 `long_table` 与 `wide_matrix` 两种宿主谱布局；
- 支持 `keep_local` / `overwrite_remote` / `append_only` 三种冲突解决策略；
- 每次 `commit_sync` 自动保存本地快照 JSON 并记录 `biobank_sync_runs` 审计记录。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from src.backend.strain_db import StrainDBManager

from .connectors.base import TabularDataset
from .connectors.plugin_manager import ConnectorPluginManager
from .schema import ensure_biobank_schema
from .secret_store import BiobankSecretStore

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_DB_PATH = _PROJECT_ROOT / "database" / "strain.db"
DEFAULT_SNAPSHOTS_DIR = _PROJECT_ROOT / "storage" / "biobank" / "snapshots"

_FALLBACK_SECRET_KEYS = frozenset(
    {
        "client_secret",
        "app_secret",
        "access_token",
        "refresh_token",
        "open_id",
        "api_key",
        "token",
        "password",
    }
)

_STRAIN_FIELD_ALIASES: Dict[str, Tuple[str, ...]] = {
    "sample_code": ("sample_code", "samplecode", "code", "样本编号", "菌株编号", "编号"),
    "name": ("name", "sample_name", "strain_name", "名称", "样本名称", "菌株名", "噬菌体名称"),
    "species": ("species", "物种", "种名"),
    "strain": ("strain", "菌株", "株号"),
    "sample_type": ("sample_type", "sampletype", "type", "样本类型", "类型"),
    "host": ("host", "宿主"),
    "source": ("source", "来源"),
    "accession": ("accession", "登录号", "ncbi_accession"),
    "collection_date": ("collection_date", "collectiondate", "采集日期", "日期"),
    "country": ("country", "国家", "地区"),
    "sequence": ("sequence", "序列"),
}

_ASSAY_LONG_ALIASES: Dict[str, Tuple[str, ...]] = {
    "phage_name": ("phage_name", "phage", "噬菌体", "噬菌体名称"),
    "host_name": ("host_name", "host", "宿主", "宿主菌", "宿主名称"),
    "host_species": ("host_species", "宿主物种", "species"),
    "assay_type": ("assay_type", "method", "测定方法", "方法"),
    "spot_grade": ("spot_grade", "grade", "裂解等级", "等级", "斑型"),
    "lysis_score": ("lysis_score", "score", "裂解评分", "评分"),
    "eop": ("eop", "效率", "成斑率"),
    "plaque_diameter_mm": ("plaque_diameter_mm", "plaque_mm", "噬斑直径"),
    "halo_diameter_mm": ("halo_diameter_mm", "halo_mm", "晕环直径"),
    "moi": ("moi",),
    "assay_date": ("assay_date", "date", "测定日期", "日期"),
    "operator": ("operator", "操作员"),
    "notes": ("notes", "remark", "备注"),
}

_SPOT_GRADE_SCORES: Dict[str, int] = {
    "CL": 4,
    "+++": 3,
    "3+": 3,
    "++": 2,
    "2+": 2,
    "+": 1,
    "1+": 1,
    "±": 1,
    "+/-": 1,
    "-": 0,
}


def _to_float_or_none(value: Any) -> Optional[float]:
    if value is None or str(value).strip() == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int_or_none(value: Any) -> Optional[int]:
    if value is None or str(value).strip() == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _build_col_index(
    headers: List[str],
    mapping: Optional[Dict[str, Any]],
    aliases: Dict[str, Tuple[str, ...]],
) -> Dict[str, int]:
    header_lower = {h.strip().lower(): idx for idx, h in enumerate(headers) if h.strip()}
    resolved: Dict[str, int] = {}
    user_map = mapping or {}

    for target_key, alias_list in aliases.items():
        if target_key in user_map and user_map[target_key] not in (None, ""):
            mapped = user_map[target_key]
            if isinstance(mapped, int) and 0 <= mapped < len(headers):
                resolved[target_key] = mapped
                continue
            mapped_str = str(mapped).strip().lower()
            if mapped_str in header_lower:
                resolved[target_key] = header_lower[mapped_str]
                continue
        for alias in alias_list:
            if alias.lower() in header_lower:
                resolved[target_key] = header_lower[alias.lower()]
                break
    return resolved


def _cell(row: List[Any], idx: Optional[int]) -> str:
    if idx is None or idx < 0 or idx >= len(row):
        return ""
    val = row[idx]
    return "" if val is None else str(val).strip()


def _parse_assay_cell(raw_val: Any, metric_mode: str = "auto") -> Optional[Dict[str, Any]]:
    text = "" if raw_val is None else str(raw_val).strip()
    if not text or text.upper() in {"NA", "N/A", "NULL", "NONE"}:
        return None

    upper = text.upper()
    if upper in _SPOT_GRADE_SCORES:
        canonical = "CL" if upper == "CL" else text
        return {"spot_grade": canonical, "lysis_score": _SPOT_GRADE_SCORES[upper], "eop": None}

    try:
        num = float(text)
    except ValueError:
        return {"spot_grade": text, "lysis_score": 0, "eop": None}

    if metric_mode == "eop" or ("." in text and not text.endswith(".0")) or num > 4.0 or (0.0 < num < 1.0):
        score = 4 if num >= 0.5 else (3 if num >= 0.1 else (2 if num >= 0.01 else (1 if num > 0 else 0)))
        return {"spot_grade": None, "lysis_score": score, "eop": num}

    int_score = max(0, min(4, int(round(num))))
    return {"spot_grade": None, "lysis_score": int_score, "eop": None}


def _normalize_strain_rows(
    dataset: TabularDataset,
    mapping: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    col_idx = _build_col_index(dataset.headers, mapping, _STRAIN_FIELD_ALIASES)
    normalized: List[Dict[str, Any]] = []
    for raw_row in dataset.rows:
        sample_code = _cell(raw_row, col_idx.get("sample_code"))
        name = _cell(raw_row, col_idx.get("name")) or sample_code
        if not name and not sample_code:
            continue
        normalized.append(
            {
                "name": name,
                "sample_code": sample_code or None,
                "species": _cell(raw_row, col_idx.get("species")) or None,
                "strain": _cell(raw_row, col_idx.get("strain")) or None,
                "sample_type": _cell(raw_row, col_idx.get("sample_type")) or "BACTERIA",
                "host": _cell(raw_row, col_idx.get("host")) or None,
                "source": _cell(raw_row, col_idx.get("source")) or None,
                "accession": _cell(raw_row, col_idx.get("accession")) or None,
                "collection_date": _cell(raw_row, col_idx.get("collection_date")) or None,
                "country": _cell(raw_row, col_idx.get("country")) or None,
                "sequence": _cell(raw_row, col_idx.get("sequence")) or None,
            }
        )
    return normalized


def _normalize_assay_long_rows(
    dataset: TabularDataset,
    mapping: Optional[Dict[str, Any]],
    connector_id: str,
    panel_id: Optional[str],
) -> List[Dict[str, Any]]:
    col_idx = _build_col_index(dataset.headers, mapping, _ASSAY_LONG_ALIASES)
    scope = panel_id or connector_id
    normalized: List[Dict[str, Any]] = []
    for raw_row in dataset.rows:
        phage_name = _cell(raw_row, col_idx.get("phage_name"))
        host_name = _cell(raw_row, col_idx.get("host_name"))
        if not phage_name or not host_name:
            continue

        spot_grade = _cell(raw_row, col_idx.get("spot_grade")) or None
        lysis_score = _to_int_or_none(_cell(raw_row, col_idx.get("lysis_score")))
        eop = _to_float_or_none(_cell(raw_row, col_idx.get("eop")))

        if lysis_score is None and spot_grade:
            parsed = _parse_assay_cell(spot_grade)
            if parsed is not None:
                lysis_score = parsed["lysis_score"]
                if eop is None:
                    eop = parsed["eop"]

        normalized.append(
            {
                "phage_name": phage_name,
                "host_name": host_name,
                "host_species": _cell(raw_row, col_idx.get("host_species")) or None,
                "assay_type": _cell(raw_row, col_idx.get("assay_type")) or "spot",
                "spot_grade": spot_grade,
                "lysis_score": lysis_score if lysis_score is not None else 0,
                "eop": eop,
                "plaque_diameter_mm": _to_float_or_none(_cell(raw_row, col_idx.get("plaque_diameter_mm"))),
                "halo_diameter_mm": _to_float_or_none(_cell(raw_row, col_idx.get("halo_diameter_mm"))),
                "moi": _to_float_or_none(_cell(raw_row, col_idx.get("moi"))),
                "assay_date": _cell(raw_row, col_idx.get("assay_date")) or None,
                "operator": _cell(raw_row, col_idx.get("operator")) or None,
                "notes": _cell(raw_row, col_idx.get("notes")) or None,
                "external_row_key": f"{scope}::{phage_name}::{host_name}",
            }
        )
    return normalized


def _normalize_assay_wide_matrix(
    dataset: TabularDataset,
    mapping: Optional[Dict[str, Any]],
    connector_id: str,
    panel_id: Optional[str],
) -> List[Dict[str, Any]]:
    if not dataset.headers:
        return []

    user_map = mapping or {}
    phage_col_spec = user_map.get("phage_col")
    phage_col_idx = 0
    if isinstance(phage_col_spec, int) and 0 <= phage_col_spec < len(dataset.headers):
        phage_col_idx = phage_col_spec
    elif isinstance(phage_col_spec, str) and phage_col_spec.strip():
        lower_map = {h.strip().lower(): i for i, h in enumerate(dataset.headers)}
        phage_col_idx = lower_map.get(phage_col_spec.strip().lower(), 0)

    selected_hosts = user_map.get("host_cols")
    host_col_indices: List[int] = []
    if isinstance(selected_hosts, list) and selected_hosts:
        allowed_set = {str(h).strip() for h in selected_hosts if str(h).strip()}
        for idx, header in enumerate(dataset.headers):
            if idx != phage_col_idx and header.strip() in allowed_set:
                host_col_indices.append(idx)
    else:
        host_col_indices = [
            idx
            for idx, header in enumerate(dataset.headers)
            if idx != phage_col_idx and header.strip()
        ]

    metric_mode = str(user_map.get("metric_mode") or "auto")
    assay_type = str(user_map.get("assay_type") or "spot")
    scope = panel_id or connector_id
    normalized: List[Dict[str, Any]] = []

    for raw_row in dataset.rows:
        phage_name = _cell(raw_row, phage_col_idx)
        if not phage_name:
            continue
        for c_idx in host_col_indices:
            host_name = dataset.headers[c_idx].strip()
            raw_val = raw_row[c_idx] if c_idx < len(raw_row) else None
            parsed = _parse_assay_cell(raw_val, metric_mode=metric_mode)
            if parsed is None:
                continue
            normalized.append(
                {
                    "phage_name": phage_name,
                    "host_name": host_name,
                    "host_species": None,
                    "assay_type": assay_type,
                    "spot_grade": parsed["spot_grade"],
                    "lysis_score": parsed["lysis_score"],
                    "eop": parsed["eop"],
                    "plaque_diameter_mm": None,
                    "halo_diameter_mm": None,
                    "moi": None,
                    "assay_date": None,
                    "operator": None,
                    "notes": None,
                    "external_row_key": f"{scope}::{phage_name}::{host_name}",
                }
            )
    return normalized


class BiobankSyncPipeline:
    """连接器配置管理、ETL 预览比对、快照归档与事务写入引擎。"""

    def __init__(
        self,
        db_path: Optional[Union[str, Path]] = None,
        secret_store: Optional[BiobankSecretStore] = None,
        plugin_manager: Optional[ConnectorPluginManager] = None,
        snapshots_dir: Optional[Union[str, Path]] = None,
    ) -> None:
        self.db_path = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
        self.secret_store = secret_store or BiobankSecretStore()
        self.plugin_manager = plugin_manager or ConnectorPluginManager(db_path=self.db_path)
        self.snapshots_dir = Path(snapshots_dir) if snapshots_dir is not None else DEFAULT_SNAPSHOTS_DIR
        self._db_ready = False

    def _connect(self) -> sqlite3.Connection:
        if not self._db_ready:
            StrainDBManager(self.db_path).cleanup()
            self._db_ready = True
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        ensure_biobank_schema(conn.cursor())
        conn.commit()
        return conn

    def _secret_keys_for_plugin(self, plugin_id: str) -> set[str]:
        keys = set(_FALLBACK_SECRET_KEYS)
        for item in self.plugin_manager.list_plugins():
            if item["plugin_id"] == plugin_id:
                for fld in item["manifest"].get("config_schema") or []:
                    if fld.get("field_type") == "password" and fld.get("key"):
                        keys.add(str(fld["key"]))
                break
        return keys

    def _split_config_and_secrets(
        self,
        plugin_id: str,
        raw_config: Optional[Dict[str, Any]],
        explicit_secrets: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        secret_keys = self._secret_keys_for_plugin(plugin_id)
        clean_config: Dict[str, Any] = {}
        extracted_secrets: Dict[str, Any] = {}

        for key, val in (raw_config or {}).items():
            if key in secret_keys:
                extracted_secrets[key] = val
            else:
                clean_config[key] = val

        for key, val in (explicit_secrets or {}).items():
            extracted_secrets[key] = val

        return clean_config, extracted_secrets

    def _row_to_connector(self, row: sqlite3.Row) -> Dict[str, Any]:
        cid = str(row["id"])
        config_raw = row["config_json"]
        mapping_raw = row["mapping_profile_json"]
        config = json.loads(config_raw) if config_raw else {}
        mapping_profile = json.loads(mapping_raw) if mapping_raw else {}
        return {
            "id": cid,
            "plugin_id": row["plugin_id"],
            "name": row["name"],
            "enabled": bool(row["enabled"]),
            "config": config,
            "masked_secrets": self.secret_store.get_masked_secrets(cid),
            "mapping_profile": mapping_profile,
            "target_type": row["target_type"] or "matching_assays",
            "last_sync_status": row["last_sync_status"],
            "last_sync_at": row["last_sync_at"],
            "last_error": row["last_error"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def list_connectors(self) -> List[Dict[str, Any]]:
        """列出所有连接器配置（仅含脱敏后的密钥掩码）。"""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM biobank_connectors ORDER BY updated_at DESC, created_at DESC"
            ).fetchall()
            return [self._row_to_connector(r) for r in rows]
        finally:
            conn.close()

    def get_connector(self, connector_id: str) -> Dict[str, Any]:
        """查询单个连接器详情（仅含脱敏掩码）。"""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM biobank_connectors WHERE id = ?",
                (connector_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"连接器不存在: {connector_id}")
            return self._row_to_connector(row)
        finally:
            conn.close()

    def create_connector(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """创建连接器配置并隔离存储敏感密钥。"""
        plugin_id = str(payload.get("plugin_id") or "").strip()
        name = str(payload.get("name") or "").strip()
        if not plugin_id or not name:
            raise ValueError("创建连接器必须提供 plugin_id 与 name")

        # 确认插件存在
        known_ids = {item["plugin_id"] for item in self.plugin_manager.list_plugins()}
        if plugin_id not in known_ids:
            raise KeyError(f"未知的插件 ID: {plugin_id}")

        connector_id = str(payload.get("id") or "").strip() or f"conn_{uuid.uuid4().hex[:12]}"
        clean_config, extracted_secrets = self._split_config_and_secrets(
            plugin_id,
            payload.get("config"),
            payload.get("secrets"),
        )
        if extracted_secrets:
            self.secret_store.set_secrets(connector_id, extracted_secrets, merge=False)

        now = datetime.now().isoformat()
        target_type = str(payload.get("target_type") or "matching_assays")
        mapping_profile = payload.get("mapping_profile") or {}
        enabled = 1 if payload.get("enabled", True) else 0

        conn = self._connect()
        try:
            conn.execute(
                """
                INSERT INTO biobank_connectors (
                    id, plugin_id, name, enabled, config_json, mapping_profile_json,
                    target_type, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    connector_id,
                    plugin_id,
                    name,
                    enabled,
                    json.dumps(clean_config, ensure_ascii=False),
                    json.dumps(mapping_profile, ensure_ascii=False),
                    target_type,
                    now,
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get_connector(connector_id)

    def update_connector(self, connector_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """更新连接器配置；传入的敏感字段自动剥离并合并写入 SecretStore。"""
        existing = self.get_connector(connector_id)
        plugin_id = str(payload.get("plugin_id") or existing["plugin_id"]).strip()
        name = str(payload.get("name") or existing["name"]).strip()
        target_type = str(payload.get("target_type") or existing["target_type"])
        enabled = 1 if payload.get("enabled", existing["enabled"]) else 0

        raw_cfg = payload["config"] if "config" in payload else existing["config"]
        clean_config, extracted_secrets = self._split_config_and_secrets(
            plugin_id,
            raw_cfg,
            payload.get("secrets"),
        )
        if extracted_secrets:
            self.secret_store.set_secrets(connector_id, extracted_secrets, merge=True)

        mapping_profile = (
            payload["mapping_profile"] if "mapping_profile" in payload else existing["mapping_profile"]
        )
        now = datetime.now().isoformat()
        conn = self._connect()
        try:
            conn.execute(
                """
                UPDATE biobank_connectors
                SET plugin_id = ?, name = ?, enabled = ?, config_json = ?,
                    mapping_profile_json = ?, target_type = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    plugin_id,
                    name,
                    enabled,
                    json.dumps(clean_config, ensure_ascii=False),
                    json.dumps(mapping_profile, ensure_ascii=False),
                    target_type,
                    now,
                    connector_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get_connector(connector_id)

    def delete_connector(self, connector_id: str) -> bool:
        """删除连接器并同步销毁隔离密钥。"""
        conn = self._connect()
        try:
            cur = conn.execute("DELETE FROM biobank_connectors WHERE id = ?", (connector_id,))
            conn.commit()
            deleted = cur.rowcount > 0
        finally:
            conn.close()
        self.secret_store.delete_secrets(connector_id)
        return deleted

    def _get_runtime_context(self, connector_id: str) -> Tuple[Dict[str, Any], Any, Dict[str, str]]:
        record = self.get_connector(connector_id)
        instance = self.plugin_manager.get_connector_instance(record["plugin_id"])
        secrets = self.secret_store.get_secrets(connector_id)
        return record, instance, secrets

    def test_connector(self, connector_id: str) -> Dict[str, Any]:
        record, instance, secrets = self._get_runtime_context(connector_id)
        res = instance.test_connection(record["config"], secrets)
        return res.model_dump()

    def build_oauth_url(self, connector_id: str, state: Optional[str] = None) -> str:
        record, instance, _ = self._get_runtime_context(connector_id)
        return instance.build_auth_url(record["config"], state=state)

    def exchange_oauth_code(self, connector_id: str, code: str) -> Dict[str, Any]:
        record, instance, secrets = self._get_runtime_context(connector_id)
        token_dict = instance.exchange_oauth_code(record["config"], secrets, code)
        self.secret_store.set_secrets(connector_id, token_dict, merge=True)
        return {
            "ok": True,
            "connector_id": connector_id,
            "masked_secrets": self.secret_store.get_masked_secrets(connector_id),
        }

    def list_connector_sheets(self, connector_id: str) -> List[Dict[str, Any]]:
        record, instance, secrets = self._get_runtime_context(connector_id)
        sheets = instance.list_sheets(record["config"], secrets)
        return [s.model_dump() for s in sheets]

    def _fetch_and_normalize(
        self,
        connector_id: str,
        *,
        sheet_id: Optional[str],
        target_type: Optional[str],
        layout_mode: str,
        mapping: Optional[Dict[str, Any]],
        panel_id: Optional[str],
        raw_text: Optional[str],
    ) -> Tuple[Dict[str, Any], TabularDataset, str, List[Dict[str, Any]]]:
        record, instance, secrets = self._get_runtime_context(connector_id)
        resolved_target = target_type or record["target_type"] or "matching_assays"
        merged_mapping = dict(record.get("mapping_profile") or {})
        if mapping:
            merged_mapping.update(mapping)

        kwargs: Dict[str, Any] = {}
        if raw_text is not None:
            kwargs["raw_text"] = raw_text
        dataset = instance.fetch_sheet(record["config"], secrets, sheet_id=sheet_id, **kwargs)

        if resolved_target == "strain_records":
            normalized = _normalize_strain_rows(dataset, merged_mapping)
        elif layout_mode == "wide_matrix":
            normalized = _normalize_assay_wide_matrix(dataset, merged_mapping, connector_id, panel_id)
        else:
            normalized = _normalize_assay_long_rows(dataset, merged_mapping, connector_id, panel_id)

        return record, dataset, resolved_target, normalized

    def _classify_strain_diff(
        self,
        conn: sqlite3.Connection,
        rows: List[Dict[str, Any]],
    ) -> Tuple[List[Tuple[str, Optional[str], Dict[str, Any]]], Dict[str, int]]:
        existing_by_code: Dict[str, str] = {}
        existing_by_name_sp: Dict[Tuple[str, str], str] = {}
        for rec in conn.execute("SELECT id, name, species, sample_code FROM records").fetchall():
            if rec["sample_code"]:
                existing_by_code[str(rec["sample_code"]).strip()] = str(rec["id"])
            key = (str(rec["name"] or "").strip(), str(rec["species"] or "").strip())
            if key[0]:
                existing_by_name_sp[key] = str(rec["id"])

        items: List[Tuple[str, Optional[str], Dict[str, Any]]] = []
        counts = {"new": 0, "update": 0, "conflict": 0, "skip": 0}
        for row in rows:
            code = str(row.get("sample_code") or "").strip()
            name_sp = (str(row.get("name") or "").strip(), str(row.get("species") or "").strip())
            matched_id = existing_by_code.get(code) if code else None
            if not matched_id and name_sp[0]:
                matched_id = existing_by_name_sp.get(name_sp)
            if matched_id:
                counts["conflict"] += 1
                items.append(("conflict", matched_id, row))
            else:
                counts["new"] += 1
                items.append(("new", None, row))
        return items, counts

    def _classify_assay_diff(
        self,
        conn: sqlite3.Connection,
        rows: List[Dict[str, Any]],
        panel_id: Optional[str],
    ) -> Tuple[List[Tuple[str, Optional[str], Dict[str, Any]]], Dict[str, int]]:
        existing_by_ext: Dict[str, str] = {}
        existing_by_triple: Dict[Tuple[str, str, str], str] = {}
        for rec in conn.execute(
            "SELECT id, panel_id, phage_name, phage_sample_id, host_name, external_row_key FROM phage_host_assays"
        ).fetchall():
            if rec["external_row_key"]:
                existing_by_ext[str(rec["external_row_key"])] = str(rec["id"])
            p_name = str(rec["phage_name"] or rec["phage_sample_id"] or "").strip()
            h_name = str(rec["host_name"] or "").strip()
            pid = str(rec["panel_id"] or "")
            if p_name and h_name:
                existing_by_triple[(pid, p_name, h_name)] = str(rec["id"])

        items: List[Tuple[str, Optional[str], Dict[str, Any]]] = []
        counts = {"new": 0, "update": 0, "conflict": 0, "skip": 0}
        for row in rows:
            ext_key = str(row.get("external_row_key") or "")
            matched_id = existing_by_ext.get(ext_key)
            if not matched_id:
                triple = (str(panel_id or ""), str(row["phage_name"]).strip(), str(row["host_name"]).strip())
                matched_id = existing_by_triple.get(triple)
            if matched_id:
                counts["conflict"] += 1
                items.append(("conflict", matched_id, row))
            else:
                counts["new"] += 1
                items.append(("new", None, row))
        return items, counts

    def preview_sync(
        self,
        connector_id: str,
        *,
        sheet_id: Optional[str] = None,
        target_type: Optional[str] = None,
        layout_mode: str = "long_table",
        mapping: Optional[Dict[str, Any]] = None,
        conflict_strategy: str = "overwrite_remote",
        panel_id: Optional[str] = None,
        raw_text: Optional[str] = None,
        limit: int = 200,
    ) -> Dict[str, Any]:
        """拉取远端/本地数据并生成字段归一化与本地冲突比对预览（不修改数据库）。"""
        del conflict_strategy
        _rec, dataset, resolved_target, normalized = self._fetch_and_normalize(
            connector_id,
            sheet_id=sheet_id,
            target_type=target_type,
            layout_mode=layout_mode,
            mapping=mapping,
            panel_id=panel_id,
            raw_text=raw_text,
        )
        conn = self._connect()
        try:
            if resolved_target == "strain_records":
                diff_items, counts = self._classify_strain_diff(conn, normalized)
            else:
                diff_items, counts = self._classify_assay_diff(conn, normalized, panel_id)
        finally:
            conn.close()

        preview_items = [
            {"status": status, "matched_id": mid, **row}
            for status, mid, row in diff_items[: max(1, limit)]
        ]
        return {
            "connector_id": connector_id,
            "target_type": resolved_target,
            "layout_mode": layout_mode,
            "total_rows": len(normalized),
            "counts": counts,
            "headers": dataset.headers,
            "sample_rows": dataset.rows[:20],
            "normalized_preview": preview_items,
            "dataset_meta": {
                "source_label": dataset.source_label,
                "source_url": dataset.source_url,
                "fetched_at": dataset.fetched_at,
                "raw_row_count": len(dataset.rows),
            },
        }

    def _apply_strain_records(
        self,
        conn: sqlite3.Connection,
        diff_items: List[Tuple[str, Optional[str], Dict[str, Any]]],
        strategy: str,
        now: str,
    ) -> Tuple[int, int, int, int]:
        inserted = updated = conflict = skipped = 0
        for status, matched_id, row in diff_items:
            if status == "conflict":
                if strategy == "keep_local":
                    conflict += 1
                    skipped += 1
                    continue
                if strategy == "overwrite_remote" and matched_id:
                    conn.execute(
                        """
                        UPDATE records
                        SET name = ?, species = ?, strain = ?, sample_type = ?,
                            host = ?, source = ?, accession = ?, collection_date = ?,
                            country = ?, sequence = ?, sample_code = COALESCE(?, sample_code)
                        WHERE id = ?
                        """,
                        (
                            row["name"],
                            row["species"],
                            row["strain"],
                            row["sample_type"],
                            row["host"],
                            row["source"],
                            row["accession"],
                            row["collection_date"],
                            row["country"],
                            row["sequence"],
                            row["sample_code"],
                            matched_id,
                        ),
                    )
                    updated += 1
                    continue

            new_id = f"rec_{uuid.uuid4().hex[:12]}"
            conn.execute(
                """
                INSERT INTO records (
                    id, name, accession, species, strain, sample_type,
                    source, host, collection_date, sample_code, sequence, country,
                    metadata, added_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id,
                    row["name"],
                    row["accession"],
                    row["species"],
                    row["strain"],
                    row["sample_type"],
                    row["source"],
                    row["host"],
                    row["collection_date"],
                    row["sample_code"],
                    row["sequence"],
                    row["country"],
                    "{}",
                    now,
                ),
            )
            inserted += 1
        return inserted, updated, conflict, skipped

    def _lookup_sample_ids(self, conn: sqlite3.Connection) -> Dict[str, str]:
        lookup: Dict[str, str] = {}
        for rec in conn.execute("SELECT id, name, sample_code FROM records").fetchall():
            rid = str(rec["id"])
            if rec["name"]:
                lookup[str(rec["name"]).strip()] = rid
            if rec["sample_code"]:
                lookup[str(rec["sample_code"]).strip()] = rid
        return lookup

    def _apply_matching_assays(
        self,
        conn: sqlite3.Connection,
        diff_items: List[Tuple[str, Optional[str], Dict[str, Any]]],
        strategy: str,
        connector_id: str,
        panel_id: Optional[str],
        now: str,
    ) -> Tuple[int, int, int, int]:
        sample_lookup = self._lookup_sample_ids(conn)
        inserted = updated = conflict = skipped = 0

        for status, matched_id, row in diff_items:
            if status == "conflict":
                if strategy == "keep_local":
                    conflict += 1
                    skipped += 1
                    continue
                if strategy == "overwrite_remote" and matched_id:
                    conn.execute(
                        """
                        UPDATE phage_host_assays
                        SET host_species = ?, assay_type = ?, lysis_score = ?, eop = ?,
                            spot_grade = ?, plaque_diameter_mm = ?, halo_diameter_mm = ?,
                            moi = ?, assay_date = ?, operator = ?, notes = ?,
                            source_type = 'connector', source_connector_id = ?,
                            external_row_key = ?, synced_at = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            row["host_species"],
                            row["assay_type"],
                            row["lysis_score"],
                            row["eop"],
                            row["spot_grade"],
                            row["plaque_diameter_mm"],
                            row["halo_diameter_mm"],
                            row["moi"],
                            row["assay_date"],
                            row["operator"],
                            row["notes"],
                            connector_id,
                            row["external_row_key"],
                            now,
                            now,
                            matched_id,
                        ),
                    )
                    updated += 1
                    continue

            assay_id = f"assay_{uuid.uuid4().hex[:12]}"
            phage_name = str(row["phage_name"])
            host_name = str(row["host_name"])
            phage_sample_id = sample_lookup.get(phage_name, phage_name)
            host_strain_id = sample_lookup.get(host_name)
            ext_key = row["external_row_key"]
            if status == "conflict" and strategy == "append_only":
                ext_key = f"{ext_key}::append::{assay_id[-6:]}"

            conn.execute(
                """
                INSERT INTO phage_host_assays (
                    id, phage_sample_id, host_strain_id, host_name, host_species,
                    assay_type, lysis_score, eop, spot_grade, plaque_diameter_mm,
                    halo_diameter_mm, moi, assay_date, operator, notes,
                    panel_id, phage_name, source_type, source_connector_id,
                    external_row_key, synced_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    assay_id,
                    phage_sample_id,
                    host_strain_id,
                    host_name,
                    row["host_species"],
                    row["assay_type"],
                    row["lysis_score"],
                    row["eop"],
                    row["spot_grade"],
                    row["plaque_diameter_mm"],
                    row["halo_diameter_mm"],
                    row["moi"],
                    row["assay_date"],
                    row["operator"],
                    row["notes"],
                    panel_id,
                    phage_name,
                    "connector",
                    connector_id,
                    ext_key,
                    now,
                    now,
                    now,
                ),
            )
            inserted += 1
        return inserted, updated, conflict, skipped

    def _write_snapshot(
        self,
        connector_id: str,
        run_id: str,
        dataset: TabularDataset,
        normalized: List[Dict[str, Any]],
        summary: Dict[str, Any],
    ) -> str:
        conn_dir = (self.snapshots_dir / connector_id).resolve()
        conn_dir.relative_to(self.snapshots_dir.resolve())
        conn_dir.mkdir(parents=True, exist_ok=True)
        snap_path = (conn_dir / f"{run_id}.json").resolve()
        snap_path.relative_to(conn_dir)

        payload = {
            "run_id": run_id,
            "connector_id": connector_id,
            "dataset": dataset.model_dump(),
            "normalized_rows": normalized,
            "summary": summary,
        }
        with open(snap_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        try:
            return str(snap_path.relative_to(_PROJECT_ROOT))
        except ValueError:
            return str(snap_path)

    def commit_sync(
        self,
        connector_id: str,
        *,
        sheet_id: Optional[str] = None,
        target_type: Optional[str] = None,
        layout_mode: str = "long_table",
        mapping: Optional[Dict[str, Any]] = None,
        conflict_strategy: str = "overwrite_remote",
        panel_id: Optional[str] = None,
        raw_text: Optional[str] = None,
    ) -> Dict[str, Any]:
        """执行数据同步：落盘快照、按策略写入 SQLite 并记录审计表 `biobank_sync_runs`。"""
        if conflict_strategy not in {"keep_local", "overwrite_remote", "append_only"}:
            raise ValueError(f"不支持的冲突策略: {conflict_strategy}")

        run_id = f"run_{uuid.uuid4().hex[:12]}"
        started_at = datetime.now(timezone.utc).isoformat()
        resolved_target = target_type or "matching_assays"
        conn = self._connect()
        try:
            _rec, dataset, resolved_target, normalized = self._fetch_and_normalize(
                connector_id,
                sheet_id=sheet_id,
                target_type=target_type,
                layout_mode=layout_mode,
                mapping=mapping,
                panel_id=panel_id,
                raw_text=raw_text,
            )
            now = datetime.now().isoformat()
            if resolved_target == "strain_records":
                diff_items, diff_counts = self._classify_strain_diff(conn, normalized)
                inserted, updated, conflict, skipped = self._apply_strain_records(
                    conn, diff_items, conflict_strategy, now
                )
            else:
                diff_items, diff_counts = self._classify_assay_diff(conn, normalized, panel_id)
                inserted, updated, conflict, skipped = self._apply_matching_assays(
                    conn, diff_items, conflict_strategy, connector_id, panel_id, now
                )
                if panel_id:
                    conn.execute(
                        "UPDATE matching_panels SET last_synced_at = ?, updated_at = ? WHERE id = ?",
                        (now, now, panel_id),
                    )

            finished_at = datetime.now(timezone.utc).isoformat()
            summary = {
                "strategy": conflict_strategy,
                "diff_counts": diff_counts,
                "inserted_count": inserted,
                "updated_count": updated,
                "conflict_count": conflict,
                "skipped_count": skipped,
            }
            snap_rel_path = self._write_snapshot(connector_id, run_id, dataset, normalized, summary)

            conn.execute(
                """
                INSERT INTO biobank_sync_runs (
                    id, connector_id, target_type, panel_id, status,
                    total_rows, inserted_count, updated_count, conflict_count, skipped_count,
                    snapshot_rel_path, diff_summary_json, error_message, started_at, finished_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    connector_id,
                    resolved_target,
                    panel_id,
                    "completed",
                    len(normalized),
                    inserted,
                    updated,
                    conflict,
                    skipped,
                    snap_rel_path,
                    json.dumps(summary, ensure_ascii=False),
                    None,
                    started_at,
                    finished_at,
                ),
            )
            conn.execute(
                """
                UPDATE biobank_connectors
                SET last_sync_status = 'completed', last_sync_at = ?, last_error = NULL, updated_at = ?
                WHERE id = ?
                """,
                (finished_at, now, connector_id),
            )
            conn.commit()
            return self.get_sync_run(run_id)
        except Exception as exc:
            finished_at = datetime.now(timezone.utc).isoformat()
            now = datetime.now().isoformat()
            conn.rollback()
            conn.execute(
                """
                INSERT INTO biobank_sync_runs (
                    id, connector_id, target_type, panel_id, status,
                    total_rows, inserted_count, updated_count, conflict_count, skipped_count,
                    error_message, started_at, finished_at
                )
                VALUES (?, ?, ?, ?, 'failed', 0, 0, 0, 0, 0, ?, ?, ?)
                """,
                (run_id, connector_id, resolved_target, panel_id, str(exc), started_at, finished_at),
            )
            conn.execute(
                """
                UPDATE biobank_connectors
                SET last_sync_status = 'failed', last_sync_at = ?, last_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (finished_at, str(exc), now, connector_id),
            )
            conn.commit()
            logger.error("Biobank sync 失败 (connector=%s, run=%s): %s", connector_id, run_id, exc)
            raise
        finally:
            conn.close()

    def _row_to_sync_run(self, row: sqlite3.Row) -> Dict[str, Any]:
        raw_diff = row["diff_summary_json"]
        return {
            "id": row["id"],
            "connector_id": row["connector_id"],
            "target_type": row["target_type"],
            "panel_id": row["panel_id"],
            "status": row["status"],
            "total_rows": row["total_rows"],
            "inserted_count": row["inserted_count"],
            "updated_count": row["updated_count"],
            "conflict_count": row["conflict_count"],
            "skipped_count": row["skipped_count"],
            "snapshot_rel_path": row["snapshot_rel_path"],
            "diff_summary": json.loads(raw_diff) if raw_diff else None,
            "error_message": row["error_message"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
        }

    def get_sync_run(self, run_id: str) -> Dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM biobank_sync_runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                raise KeyError(f"同步记录不存在: {run_id}")
            return self._row_to_sync_run(row)
        finally:
            conn.close()

    def list_sync_runs(self, connector_id: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            if connector_id:
                rows = conn.execute(
                    "SELECT * FROM biobank_sync_runs WHERE connector_id = ? ORDER BY started_at DESC LIMIT ?",
                    (connector_id, max(1, limit)),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM biobank_sync_runs ORDER BY started_at DESC LIMIT ?",
                    (max(1, limit),),
                ).fetchall()
            return [self._row_to_sync_run(r) for r in rows]
        finally:
            conn.close()

    def get_sync_run_snapshot(self, run_id: str) -> Optional[Dict[str, Any]]:
        run = self.get_sync_run(run_id)
        rel = run.get("snapshot_rel_path")
        if not rel:
            return None
        cand = Path(rel)
        if not cand.is_absolute():
            cand = (_PROJECT_ROOT / cand).resolve()
        else:
            cand = cand.resolve()
        if not cand.is_file():
            fallback = (self.snapshots_dir / run["connector_id"] / f"{run_id}.json").resolve()
            if not fallback.is_file():
                return None
            cand = fallback
        return json.loads(cand.read_text(encoding="utf-8"))
