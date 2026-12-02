# -*- coding: utf-8 -*-
"""
Biobank 新规则菌毒种批量保藏编排服务 (PreservationService)。

职责：
- 维护实验室属码规则与实时统计（库存、盒数、中间空缺流水号、下一分配号/盒位）；
- 算号预检（优先拉取最新在线表 -> 空缺优先/顺延分配编号与 3 连管盒位 -> 未规划属默认杂菌并推荐新属码）；
- 本地原子落盘（records + sequences 16S 关联 + preservation_batches 审计单 + 预留打印载荷）；
- 驱动远端共享文档直写、失败保留本地 + 按分表生成标准 TSV 兜底与一键重试。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple, Union

from src.backend.sequence_db import SequenceDBManager, get_sequence_db_manager
from src.backend.strain_db import StrainDBManager

from .connectors.tencent_docs_browser import (
    TencentDocsBrowserConnector,
    _sanitize_profile_name,
    parse_xlsx_workbook_sheets,
)
from .freezer_binding import (
    apply_physical_bindings_in_tx,
    commit_claim_legacy_records,
    extract_logical_box_code,
    load_freezers_rows,
    parse_tube_slot_labels,
    preview_claim_legacy_records,
    resolve_physical_bindings_for_plan,
)
from .freezer_box_transfer import (
    commit_move_boxes,
    preview_move_boxes,
)
from .preservation_allocator import (
    LabelPrinterAdapter,
    NoopLabelPrinterAdapter,
    allocate_slots_gap_first,
    build_label_print_payload,
    build_tsv_by_sheet,
    serial_to_box_location,
    suggest_genus_code,
)
from .remote_sheet_writer import RemoteSheetWriter, RemoteWriteResult, TencentDocsBrowserWriter
from .schema import ensure_biobank_schema
from .strain_sheet_normalizer import ALL_STRAIN_SHEETS_ID, merge_strain_metadata
from .sync_pipeline import DEFAULT_DB_PATH, BiobankSyncPipeline

logger = logging.getLogger(__name__)

_GENUS_CODE_PATTERN = re.compile(r"^([A-Z]{4}|ZJ)$")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_row_metadata_for_db(item: Dict[str, Any]) -> Dict[str, Any]:
    meta: Dict[str, Any] = {
        "storageDate": item.get("storage_date") or "",
        "sourceFlag": item.get("source_flag") or "-",
        "genusCode": item.get("genus_code") or "",
        "sourceSheet": item.get("sheet_name") or "",
        "rawLocation": item.get("position") or "",
        "boxCode": item.get("box_code") or "",
        "slotRange": item.get("slot_range") or "",
        "isVerified": str(item.get("is_verified") or "是"),
        "isSequenced": str(item.get("is_sequenced") or ("是" if item.get("sequence") else "否")),
    }
    optional_pairs = (
        ("originalCode", "original_code"),
        ("virulenceGenes", "virulence_genes"),
        ("growthTemp", "growth_temp"),
        ("selectivePlate1", "selective_plate1"),
        ("selectivePlate2", "selective_plate2"),
        ("oxidaseTest", "oxidase_test"),
        ("catalaseTest", "catalase_test"),
        ("isAmplificationHost", "is_amplification_host"),
        ("canBeLysed", "can_be_lysed"),
        ("lyticPhageIds", "lytic_phage_ids"),
        ("commercialProductLysisTest", "commercial_product_lysis_test"),
    )
    for meta_key, src_key in optional_pairs:
        val = str(item.get(src_key) or "").strip()
        if val:
            meta[meta_key] = val
    return {k: v for k, v in meta.items() if v not in (None, "")}


def _extract_sequence_from_item(item: Dict[str, Any]) -> Tuple[str, bool]:
    """从保藏条目中提取纯序列文本，并返回是否绑定了有效序列/FASTA。"""
    raw_seq = str(item.get("sequence") or "").strip()
    raw_fasta = str(item.get("sequence_fasta") or "").strip()
    if raw_seq:
        return raw_seq, True
    if not raw_fasta:
        return "", False
    lines = [
        line.strip()
        for line in raw_fasta.splitlines()
        if line.strip() and not line.strip().startswith(">")
    ]
    return "".join(lines), True


def _derive_manual_bindings_from_items(
    raw_items: Sequence[Dict[str, Any]],
    explicit_bindings: Optional[Dict[str, Dict[str, Any]]],
) -> Optional[Dict[str, Dict[str, Any]]]:
    """若未显式传入 physical_bindings，则从预检透传的 item.physical_binding 恢复手动选择。"""
    if explicit_bindings is not None:
        return explicit_bindings
    derived: Dict[str, Dict[str, Any]] = {}
    for item in raw_items:
        pb = item.get("physical_binding")
        if not isinstance(pb, dict):
            continue
        logical_box = extract_logical_box_code(
            item.get("position"), item.get("box_id"), item.get("metadata")
        )
        if not logical_box or logical_box in derived:
            continue
        mode = str(pb.get("match_mode") or "").strip().lower()
        if mode == "logical_only":
            derived[logical_box] = {"mode": "logical_only"}
        elif mode == "manual_box":
            derived[logical_box] = {
                "mode": "box",
                "freezer_id": pb.get("freezer_id"),
                "shelf_id": pb.get("shelf_id"),
                "cabinet_id": pb.get("cabinet_id"),
                "drawer_id": pb.get("drawer_id"),
                "physical_box_id": pb.get("physical_box_id"),
                "rename_cabinet_to_genus": bool(pb.get("will_rename_cabinet")),
            }
        elif mode == "manual_rack":
            derived[logical_box] = {
                "mode": "rack",
                "freezer_id": pb.get("freezer_id"),
                "shelf_id": pb.get("shelf_id"),
                "cabinet_id": pb.get("cabinet_id"),
                "rename_cabinet_to_genus": bool(pb.get("will_rename_cabinet")),
            }
    return derived or None


def _prepare_items_for_binding(raw_items: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """补齐待提交条目的逻辑 box_id 与 position，便于精确物理匹配。"""
    prepared: List[Dict[str, Any]] = []
    for item in raw_items:
        genus_code = str(item.get("genus_code") or "").strip().upper()
        serial_num = int(item["serial_number"])
        slot_fallback = serial_to_box_location(genus_code, serial_num)
        prepared.append(
            {
                **item,
                "genus_code": genus_code,
                "box_id": str(item.get("box_id") or slot_fallback["box_id"]),
                "position": str(item.get("position") or slot_fallback["position"]),
            }
        )
    return prepared


class PreservationService:
    """新规则菌株批量保藏服务。"""

    def __init__(
        self,
        db_path: Optional[Union[str, Path]] = None,
        *,
        pipeline: Optional[BiobankSyncPipeline] = None,
        sequence_db: Optional[SequenceDBManager] = None,
        remote_writer: Optional[RemoteSheetWriter] = None,
        printer_adapter: Optional[LabelPrinterAdapter] = None,
        genus_resolver: Optional[Callable[[str, str], Dict[str, Any]]] = None,
    ) -> None:
        self.pipeline = pipeline or BiobankSyncPipeline(db_path=db_path or DEFAULT_DB_PATH)
        self.db_path = Path(db_path) if db_path is not None else self.pipeline.db_path
        self.sequence_db = sequence_db or get_sequence_db_manager()
        self.remote_writer = remote_writer
        self.printer_adapter = printer_adapter or NoopLabelPrinterAdapter()
        self._genus_resolver = genus_resolver
        self._db_ready = False

    def _get_genus_resolver(self) -> Optional[Callable[[str, str], Dict[str, Any]]]:
        """获取延迟加载的本地词典属名解析器（离线/无词典环境安全降级）。"""
        if self._genus_resolver is not None:
            return self._genus_resolver
        try:
            from src.utils.translation.translation_data_manager import get_translation_data_manager

            mgr = get_translation_data_manager()
            resolver = getattr(mgr, "resolve_genus_names", None)
            if callable(resolver):
                def _wrapped_resolver(sp_cn: str, sp_latin: str) -> Dict[str, Any]:
                    res = resolver(sp_cn, sp_latin)
                    return res if isinstance(res, dict) else {}

                return _wrapped_resolver
        except Exception as exc:
            logger.debug("加载翻译词典属名解析器失败（已降级）: %s", exc)
        return None

    def suggest_genus_rule(
        self,
        genus_cn: str = "",
        genus_latin: str = "",
        *,
        species_cn: str = "",
        species_latin: str = "",
    ) -> Dict[str, Any]:
        """结合本地生物医学词典与 pypinyin 推导 4 位细菌属码建议。"""
        rules = self.list_genus_rules_with_stats()
        existing = {str(r["genus_code"]).upper() for r in rules}
        return suggest_genus_code(
            genus_cn,
            genus_latin,
            existing_codes=existing,
            genus_resolver=self._get_genus_resolver(),
            species_cn=species_cn,
            species_latin=species_latin,
        )

    def _connect(self) -> sqlite3.Connection:
        if not self._db_ready:
            StrainDBManager(self.db_path).cleanup()
            self._db_ready = True
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        ensure_biobank_schema(conn.cursor())
        conn.commit()
        return conn

    def _resolve_strain_connector(self, connector_id: Optional[str]) -> Optional[Dict[str, Any]]:
        if connector_id:
            try:
                return self.pipeline.get_connector(connector_id)
            except KeyError:
                return None
        for item in self.pipeline.list_connectors():
            if item.get("enabled") and item.get("target_type") == "strain_records":
                return item
        return None

    def _existing_serials_by_genus(self, conn: sqlite3.Connection) -> Dict[str, set[int]]:
        used: Dict[str, set[int]] = {}
        rows = conn.execute(
            "SELECT code_genus, code_serial, sample_code FROM records"
        ).fetchall()
        for rec in rows:
            genus = str(rec["code_genus"] or "").strip().upper()
            serial = rec["code_serial"]
            if (not genus or serial is None) and rec["sample_code"]:
                m = re.match(r"^([A-Z]{4}|ZJ)(\d{3,6})$", str(rec["sample_code"]).strip().upper())
                if m:
                    genus = m.group(1)
                    serial = int(m.group(2))
            if genus and serial is not None:
                used.setdefault(genus, set()).add(int(serial))
        return used

    def list_genus_rules_with_stats(self) -> List[Dict[str, Any]]:
        """返回所有属码规则及对应的库存数量、盒数、中间空缺号和下一个建议编号/位置。"""
        conn = self._connect()
        try:
            rule_rows = conn.execute(
                """
                SELECT genus_code, genus_cn, genus_latin, sheet_name, is_builtin, notes, created_at, updated_at
                FROM biobank_genus_rules
                ORDER BY is_builtin DESC, genus_code ASC
                """
            ).fetchall()
            used_map = self._existing_serials_by_genus(conn)
            box_sets: Dict[str, set[str]] = {}
            for rec in conn.execute("SELECT code_genus, box_id FROM records WHERE code_genus IS NOT NULL").fetchall():
                g = str(rec["code_genus"] or "").strip().upper()
                b = str(rec["box_id"] or "").strip()
                if g and b:
                    box_sets.setdefault(g, set()).add(b)
        finally:
            conn.close()

        results: List[Dict[str, Any]] = []
        for row in rule_rows:
            code = str(row["genus_code"]).strip().upper()
            serials = used_map.get(code, set())
            max_serial = max(serials) if serials else 0
            gaps = [num for num in range(1, max_serial + 1) if num not in serials]
            next_serial = gaps[0] if gaps else (max_serial + 1)
            next_slot = serial_to_box_location(code, next_serial)
            results.append(
                {
                    "genus_code": code,
                    "genus_cn": row["genus_cn"],
                    "genus_latin": row["genus_latin"] or "",
                    "sheet_name": row["sheet_name"],
                    "is_builtin": bool(row["is_builtin"]),
                    "notes": row["notes"] or "",
                    "in_stock_count": len(serials),
                    "box_count": len(box_sets.get(code, set())),
                    "max_serial": max_serial,
                    "gap_serials": gaps[:20],
                    "gap_count": len(gaps),
                    "next_serial": next_serial,
                    "next_sample_code": next_slot["sample_code"],
                    "next_position": next_slot["position"],
                    "updated_at": row["updated_at"],
                }
            )
        return results

    def upsert_genus_rule(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """新增或更新实验室细菌属码规则。"""
        code = str(payload.get("genus_code") or "").strip().upper()
        if not _GENUS_CODE_PATTERN.match(code):
            raise ValueError("属码必须为 4 位大写字母（或杂菌简码 ZJ）")
        genus_cn = str(payload.get("genus_cn") or "").strip()
        if not genus_cn:
            raise ValueError("必须填写中文属名")
        genus_latin = str(payload.get("genus_latin") or "").strip()
        sheet_name = str(payload.get("sheet_name") or ("杂菌" if code == "ZJ" else code)).strip()
        notes = str(payload.get("notes") or "").strip()
        now = _utc_now_iso()

        conn = self._connect()
        try:
            existing = conn.execute(
                "SELECT is_builtin, created_at FROM biobank_genus_rules WHERE genus_code = ?",
                (code,),
            ).fetchone()
            is_builtin = int(existing["is_builtin"]) if existing is not None else 0
            created_at = str(existing["created_at"]) if existing and existing["created_at"] else now
            conn.execute(
                """
                INSERT OR REPLACE INTO biobank_genus_rules (
                    genus_code, genus_cn, genus_latin, sheet_name, is_builtin, notes, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (code, genus_cn, genus_latin, sheet_name, is_builtin, notes, created_at, now),
            )
            conn.commit()
        finally:
            conn.close()
        return next(r for r in self.list_genus_rules_with_stats() if r["genus_code"] == code)

    def sync_genus_rules_from_connector(self, connector_id: Optional[str] = None) -> Dict[str, Any]:
        """从远端在线表格 `编码汇总` 工作表同步增量属码。"""
        connector = self._resolve_strain_connector(connector_id)
        if connector is None:
            raise KeyError("未找到可用的菌毒种库在线连接器")
        _rec, dataset, _t, _n, _s = self.pipeline._fetch_and_normalize_detailed(  # noqa: SLF001
            connector["id"],
            sheet_id="编码汇总",
            target_type="strain_records",
            layout_mode="long_table",
            mapping=None,
            panel_id=None,
            raw_text=None,
            force_refresh=True,
        )
        added = 0
        now = _utc_now_iso()
        resolver = self._get_genus_resolver()
        conn = self._connect()
        try:
            for row in dataset.rows:
                cn_name = str(row[0]).strip() if len(row) > 0 and row[0] is not None else ""
                code = str(row[1]).strip().upper() if len(row) > 1 and row[1] is not None else ""
                if not cn_name or not _GENUS_CODE_PATTERN.match(code):
                    continue
                genus_latin = ""
                if resolver is not None and code != "ZJ":
                    try:
                        resolved = resolver(cn_name, "")
                        if isinstance(resolved, dict):
                            genus_latin = str(resolved.get("genus_latin") or "").strip()
                    except Exception as exc:
                        logger.debug("同步属码自动补全拉丁属名失败 (%s): %s", cn_name, exc)
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO biobank_genus_rules (
                        genus_code, genus_cn, genus_latin, sheet_name, is_builtin, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, 0, ?, ?)
                    """,
                    (code, cn_name, genus_latin, "杂菌" if code == "ZJ" else code, now, now),
                )
                added += int(cur.rowcount or 0)
                if cur.rowcount == 0 and genus_latin:
                    conn.execute(
                        """
                        UPDATE biobank_genus_rules
                        SET genus_latin = ?, updated_at = ?
                        WHERE genus_code = ? AND COALESCE(TRIM(genus_latin), '') = ''
                        """,
                        (genus_latin, now, code),
                    )
            conn.commit()
        finally:
            conn.close()
        return {"ok": True, "added_count": added, "rules": self.list_genus_rules_with_stats()}

    def _load_row_locator(self, connector: Optional[Dict[str, Any]]) -> Dict[str, Dict[str, int]]:
        if connector is None:
            return {}
        plugin_id = str(connector.get("plugin_id") or "")
        cfg = dict(connector.get("config") or {})
        xlsx_path: Optional[Path] = None

        if plugin_id == "tencent_docs_browser":
            bc = TencentDocsBrowserConnector()
            profile_dir = bc.get_profile_dir(_sanitize_profile_name(cfg.get("profile_name")))
            cand = profile_dir / "export_cache.xlsx"
            if cand.is_file():
                xlsx_path = cand
        elif plugin_id == "local_file_sync":
            raw_p = str(cfg.get("path") or "").strip()
            if raw_p:
                cand = Path(raw_p).expanduser().resolve()
                if cand.is_file() and cand.suffix.lower() == ".xlsx":
                    xlsx_path = cand

        if xlsx_path is None:
            return {}

        try:
            sheets = parse_xlsx_workbook_sheets(xlsx_path)
        except Exception as exc:
            logger.debug("解析预铺孔位行号映射失败（已忽略）: %s", exc)
            return {}

        locator: Dict[str, Dict[str, int]] = {}
        for meta, ds in sheets:
            lowered = {str(h).strip().lower(): i for i, h in enumerate(ds.headers)}
            loc_idx = lowered.get("保存位置") or lowered.get("位置")
            if loc_idx is None:
                loc_idx = lowered.get("location")
            if loc_idx is None:
                continue
            sheet_map: Dict[str, int] = {}
            for offset, r in enumerate(ds.rows):
                if loc_idx < len(r) and r[loc_idx]:
                    pos = str(r[loc_idx]).strip().upper()
                    if pos and pos not in sheet_map:
                        sheet_map[pos] = offset + 2
            locator[meta.title.strip()] = sheet_map
        return locator

    def _refresh_from_remote_before_plan(self, connector_id: str) -> Tuple[bool, Optional[str]]:
        try:
            _rec, dataset, resolved_target, normalized, clean_stats = (
                self.pipeline._fetch_and_normalize_detailed(  # noqa: SLF001
                    connector_id,
                    sheet_id=ALL_STRAIN_SHEETS_ID,
                    target_type="strain_records",
                    layout_mode="long_table",
                    mapping=None,
                    panel_id=None,
                    raw_text=None,
                    force_refresh=True,
                )
            )
            self.pipeline.commit_sync(
                connector_id,
                sheet_id=ALL_STRAIN_SHEETS_ID,
                target_type="strain_records",
                conflict_strategy="overwrite_remote",
                skip_unchanged_rows=True,
                preloaded=(dataset, resolved_target, normalized, clean_stats),
            )
            return True, None
        except Exception as exc:
            logger.warning("保藏算号前刷新远端在线表失败，将按本地最新缓存算号: %s", exc)
            return False, str(exc)

    def plan_preservation(
        self,
        items: Sequence[Dict[str, Any]],
        *,
        connector_id: Optional[str] = None,
        refresh_remote: bool = True,
        physical_bindings: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """预检算号：可选先拉取最新远端表，再按空缺优先+顺延计算编号与冻存盒位置，并匹配物理冰箱。"""
        connector = self._resolve_strain_connector(connector_id)
        remote_refreshed = False
        remote_warning: Optional[str] = None
        if connector is not None and refresh_remote:
            remote_refreshed, remote_warning = self._refresh_from_remote_before_plan(connector["id"])

        rules = self.list_genus_rules_with_stats()
        conn = self._connect()
        try:
            used_map = self._existing_serials_by_genus(conn)
            freezers = load_freezers_rows(conn)
        finally:
            conn.close()

        row_locator = self._load_row_locator(connector)
        planned_items = allocate_slots_gap_first(
            used_map,
            items,
            rules=rules,
            row_locator_by_sheet=row_locator,
            genus_resolver=self._get_genus_resolver(),
        )
        binding_plan = resolve_physical_bindings_for_plan(
            freezers,
            planned_items,
            manual_bindings=physical_bindings,
        )
        for item, item_binding in zip(planned_items, binding_plan["item_bindings"]):
            item["physical_binding"] = item_binding

        return {
            "connector_id": connector["id"] if connector else None,
            "connector_name": connector["name"] if connector else None,
            "remote_refreshed": remote_refreshed,
            "remote_warning": remote_warning,
            "rules": rules,
            "items": planned_items,
            "freezer_options": binding_plan["freezer_options"],
            "box_bindings": binding_plan["box_bindings"],
        }

    def _build_remote_writer(self, connector: Optional[Dict[str, Any]]) -> Optional[RemoteSheetWriter]:
        if self.remote_writer is not None:
            return self.remote_writer
        if connector is None:
            return None
        if connector.get("plugin_id") == "tencent_docs_browser":
            return TencentDocsBrowserWriter()
        return None

    def _execute_remote_write(
        self,
        connector: Optional[Dict[str, Any]],
        items: List[Dict[str, Any]],
    ) -> RemoteWriteResult:
        if connector is None:
            return RemoteWriteResult(
                ok=False,
                failed_codes=[str(it.get("sample_code") or "") for it in items],
                message="未关联远端在线表格连接器，仅保留本地入库记录，可复制 TSV 手动粘贴。",
            )
        writer = self._build_remote_writer(connector)
        if writer is None:
            return RemoteWriteResult(
                ok=False,
                failed_codes=[str(it.get("sample_code") or "") for it in items],
                message=f"连接器类型 {connector.get('plugin_id')} 暂不支持自动直写，请复制下方 TSV 手动同步。",
            )
        secrets = self.pipeline.secret_store.get_secrets(connector["id"])
        return writer.write_strain_items(connector.get("config") or {}, secrets, items, verify_after_write=True)

    def commit_preservation(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """原子保存本地记录、16S 序列、物理冰箱绑定、保藏批次单与预留打印载荷，并可选同步写回远端。"""
        raw_items: List[Dict[str, Any]] = list(payload.get("items") or [])
        if not raw_items:
            raise ValueError("待保藏菌株列表不能为空")

        connector_id = payload.get("connector_id")
        connector = self._resolve_strain_connector(connector_id)
        source_module = str(payload.get("source_module") or "manual").strip()
        sync_to_remote = bool(payload.get("sync_to_remote", True))
        explicit_bindings = payload.get("physical_bindings")
        manual_bindings = _derive_manual_bindings_from_items(
            raw_items,
            explicit_bindings if isinstance(explicit_bindings, dict) else None,
        )

        batch_id = f"pres_{uuid.uuid4().hex[:12]}"
        now_utc = _utc_now_iso()
        now_local = datetime.now().isoformat()

        conn = self._connect()
        committed_items: List[Dict[str, Any]] = []
        prepared_items = _prepare_items_for_binding(raw_items)
        tsv_by_sheet = build_tsv_by_sheet(prepared_items)
        tour_stops: List[Dict[str, Any]] = []
        try:
            existing_codes = {
                str(r["sample_code"]).strip().upper()
                for r in conn.execute("SELECT sample_code FROM records WHERE sample_code IS NOT NULL").fetchall()
            }
            seen_batch_codes: set[str] = set()
            for item in prepared_items:
                code = str(item.get("sample_code") or "").strip().upper()
                if not code:
                    raise ValueError("存在未分配编号的条目，请先执行算号预检")
                if code in existing_codes:
                    raise ValueError(f"菌株编号 {code} 已在本地库中存在，请重新刷新算号避免撞号")
                if code in seen_batch_codes:
                    raise ValueError(f"同批次内存在重复编号 {code}")
                seen_batch_codes.add(code)

            freezers = load_freezers_rows(conn)
            binding_plan = resolve_physical_bindings_for_plan(
                freezers,
                prepared_items,
                manual_bindings=manual_bindings,
            )
            conflict_boxes = [b for b in binding_plan["box_bindings"] if b.get("physical_conflict")]
            if conflict_boxes:
                first_bad = conflict_boxes[0]
                raise ValueError(
                    f"物理冰箱绑定冲突 ({first_bad.get('logical_box_code') or ''}): "
                    f"{first_bad.get('conflict_reason') or '孔位已被占用'}"
                )

            entries_with_bindings: List[Dict[str, Any]] = []
            for item, item_binding in zip(prepared_items, binding_plan["item_bindings"]):
                item_id = f"pitem_{uuid.uuid4().hex[:12]}"
                record_id = f"rec_{uuid.uuid4().hex[:12]}"
                code = str(item["sample_code"]).strip().upper()
                genus_code = str(item["genus_code"]).strip().upper()
                serial_num = int(item["serial_number"])
                sheet_name = str(item.get("sheet_name") or ("杂菌" if genus_code == "ZJ" else genus_code)).strip()
                species_cn = str(item.get("species_cn") or "").strip()
                species_latin = str(item.get("species_latin") or "").strip()
                species_val = species_cn or species_latin or str(item.get("species") or code)
                source_flag = str(item.get("source_flag") or "-").strip() or "-"
                logical_box_id = str(item["box_id"])
                position = str(item["position"])
                storage_date = str(item.get("storage_date") or datetime.now().strftime("%Y-%m-%d"))
                original_code = str(item.get("original_code") or "").strip()
                strain_val = original_code or str(item.get("strain") or "").strip()
                country_val = str(item.get("country") or "").strip()
                source_val = str(item.get("source") or "").strip()
                host_val = str(item.get("host") or "").strip()
                sequence_text, has_seq_binding = _extract_sequence_from_item(item)
                explicit_seq_type = str(item.get("sequence_type") or "").strip()
                record_seq_type = explicit_seq_type or ("DNA" if has_seq_binding else None)

                logical_box_code = extract_logical_box_code(position, logical_box_id, item.get("metadata"))
                tube_slots = parse_tube_slot_labels(position, item.get("metadata"))
                is_physically_bound = bool(
                    item_binding.get("freezer_id") and item_binding.get("physical_box_id")
                )
                db_freezer_id = item_binding["freezer_id"] if is_physically_bound else None
                db_shelf_id = item_binding["shelf_id"] if is_physically_bound else None
                db_cabinet_id = item_binding["cabinet_id"] if is_physically_bound else None
                db_drawer_id = item_binding["drawer_id"] if is_physically_bound else None
                db_box_id = item_binding["physical_box_id"] if is_physically_bound else logical_box_id

                meta_dict = _normalize_row_metadata_for_db(
                    {
                        **item,
                        "sample_code": code,
                        "genus_code": genus_code,
                        "sheet_name": sheet_name,
                        "box_code": logical_box_code or logical_box_id,
                        "position": position,
                        "storage_date": storage_date,
                        "source_flag": source_flag,
                        "original_code": original_code,
                        "sequence": sequence_text,
                    }
                )
                if is_physically_bound:
                    meta_dict["physicalBoxId"] = db_box_id
                    meta_dict["tubeSlots"] = tube_slots

                merged_meta = merge_strain_metadata(
                    None,
                    meta_dict,
                    connector_id=connector["id"] if connector else None,
                    sheet_id=sheet_name,
                    synced_at=now_local,
                    missing_from_remote=False,
                )

                conn.execute(
                    """
                    INSERT INTO records (
                        id, name, accession, species, strain, sample_type, sequence_type,
                        source, host, collection_date,
                        freezer_id, shelf_id, cabinet_id, drawer_id, box_id, position,
                        sample_code, code_source, code_category, code_genus, code_serial,
                        sequence, country, metadata, added_at
                    )
                    VALUES (?, ?, ?, ?, ?, 'Bacteria', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'B', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record_id,
                        code,
                        item.get("accession") or None,
                        species_val,
                        strain_val or None,
                        record_seq_type,
                        source_val or None,
                        host_val or None,
                        storage_date,
                        db_freezer_id,
                        db_shelf_id,
                        db_cabinet_id,
                        db_drawer_id,
                        db_box_id,
                        position,
                        code,
                        source_flag,
                        genus_code,
                        serial_num,
                        sequence_text or None,
                        country_val or None,
                        json.dumps(merged_meta, ensure_ascii=False),
                        now_local,
                    ),
                )

                target_excel_row = item.get("target_excel_row")
                committed_entry = {
                    **item,
                    "id": item_id,
                    "batch_id": batch_id,
                    "record_id": record_id,
                    "sample_code": code,
                    "source_flag": source_flag,
                    "genus_code": genus_code,
                    "sheet_name": sheet_name,
                    "serial_number": serial_num,
                    "species_cn": species_cn,
                    "species_latin": species_latin,
                    "box_id": logical_box_id,
                    "position": position,
                    "physical_binding": item_binding,
                    "target_excel_row": int(target_excel_row) if target_excel_row else None,
                    "is_gap_fill": bool(item.get("is_gap_fill")),
                    "storage_date": storage_date,
                    "original_code": original_code,
                    "country": country_val,
                    "source": source_val,
                    "host": host_val,
                    "sequence": sequence_text,
                    "local_status": "committed",
                    "remote_status": "pending" if sync_to_remote else "skipped",
                    "print_status": "pending",
                }
                conn.execute(
                    """
                    INSERT INTO preservation_batch_items (
                        id, batch_id, record_id, sample_code, source_flag, genus_code, sheet_name,
                        serial_number, species_cn, species_latin, box_id, position, target_excel_row,
                        is_gap_fill, storage_date, original_code, country, source, host, sequence, metadata_json,
                        local_status, remote_status, print_status, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'committed', ?, 'pending', ?, ?)
                    """,
                    (
                        item_id,
                        batch_id,
                        record_id,
                        code,
                        source_flag,
                        genus_code,
                        sheet_name,
                        serial_num,
                        species_cn,
                        species_latin,
                        logical_box_id,
                        position,
                        committed_entry["target_excel_row"],
                        1 if committed_entry["is_gap_fill"] else 0,
                        storage_date,
                        original_code,
                        country_val,
                        source_val,
                        host_val,
                        sequence_text,
                        json.dumps(meta_dict, ensure_ascii=False),
                        committed_entry["remote_status"],
                        now_utc,
                        now_utc,
                    ),
                )
                committed_items.append(committed_entry)
                entries_with_bindings.append(
                    {
                        "record_id": record_id,
                        "sample_code": code,
                        "species": species_val,
                        "position": position,
                        "tube_slots": tube_slots,
                        "binding": item_binding,
                    }
                )

            initial_status = "pending_remote" if sync_to_remote else "local_only"
            conn.execute(
                """
                INSERT INTO preservation_batches (
                    id, connector_id, source_module, status, total_items,
                    synced_items, failed_items, print_status, tsv_by_sheet_json,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 0, 0, 'pending', ?, ?, ?)
                """,
                (
                    batch_id,
                    connector["id"] if connector else None,
                    source_module,
                    initial_status,
                    len(committed_items),
                    json.dumps(tsv_by_sheet, ensure_ascii=False),
                    now_utc,
                    now_utc,
                ),
            )
            tour_stops = apply_physical_bindings_in_tx(conn, freezers, entries_with_bindings)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        # 独立事务同步关联 16S 测序文件至 sequences.db
        for entry in committed_items:
            seq_txt = str(entry.get("sequence") or "").strip()
            if not seq_txt:
                continue
            self.sequence_db.save_sequence(
                {
                    "sample_id": entry["record_id"],
                    "sample_code": entry["sample_code"],
                    "seq_type": "16S",
                    "title": f"{entry['sample_code']} ({entry.get('species_cn') or entry.get('species_latin') or '16S'})",
                    "sequence": seq_txt,
                    "metadata": {
                        "source_module": source_module,
                        "original_code": entry.get("original_code") or "",
                    },
                }
            )

        remote_result: Optional[RemoteWriteResult] = None
        if sync_to_remote:
            remote_result = self._execute_remote_write(connector, committed_items)
            self._apply_remote_write_outcome(batch_id, committed_items, remote_result)

        batch_data = self.get_batch(batch_id)
        print_payload = build_label_print_payload(batch_data["batch"], batch_data["items"])
        self.printer_adapter.enqueue_print_job(print_payload)
        return {
            **batch_data,
            "label_print_payload": print_payload,
            "tsv_by_sheet": tsv_by_sheet,
            "remote_result": remote_result.model_dump() if remote_result else None,
            "physical_tour_stops": tour_stops,
        }

    def _apply_remote_write_outcome(
        self,
        batch_id: str,
        items: List[Dict[str, Any]],
        result: RemoteWriteResult,
    ) -> None:
        synced_set = {c.upper() for c in result.synced_codes}
        now_utc = _utc_now_iso()
        conn = self._connect()
        try:
            synced_cnt = 0
            failed_cnt = 0
            for item in items:
                code = str(item["sample_code"]).upper()
                if result.ok or code in synced_set:
                    item_status = "synced"
                    synced_cnt += 1
                    err_msg = None
                else:
                    item_status = "failed"
                    failed_cnt += 1
                    err_msg = result.message
                conn.execute(
                    """
                    UPDATE preservation_batch_items
                    SET remote_status = ?, error_message = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (item_status, err_msg, now_utc, item["id"]),
                )
            batch_status = "remote_synced" if failed_cnt == 0 else "remote_failed"
            conn.execute(
                """
                UPDATE preservation_batches
                SET status = ?, synced_items = ?, failed_items = ?, remote_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    batch_status,
                    synced_cnt,
                    failed_cnt,
                    None if failed_cnt == 0 else result.message,
                    now_utc,
                    batch_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def retry_remote_sync(self, batch_id: str) -> Dict[str, Any]:
        """对远端未同步或写回失败的保藏批次重试同步写入。"""
        data = self.get_batch(batch_id)
        batch = data["batch"]
        items = data["items"]
        pending_items = [it for it in items if it.get("remote_status") != "synced"]
        if not pending_items:
            return {
                **data,
                "label_print_payload": build_label_print_payload(batch, items),
                "tsv_by_sheet": batch.get("tsv_by_sheet") or {},
                "remote_result": RemoteWriteResult(
                    ok=True,
                    verified=True,
                    synced_codes=[str(it["sample_code"]) for it in items],
                    message="该批次记录已全部同步到远端文档。",
                ).model_dump(),
            }

        connector = self._resolve_strain_connector(batch.get("connector_id"))
        result = self._execute_remote_write(connector, pending_items)
        self._apply_remote_write_outcome(batch_id, pending_items, result)

        # 全批次总数重算（含之前已成功条目）
        updated_data = self.get_batch(batch_id)
        all_items = updated_data["items"]
        synced_total = sum(1 for it in all_items if it.get("remote_status") == "synced")
        failed_total = len(all_items) - synced_total
        conn = self._connect()
        try:
            conn.execute(
                """
                UPDATE preservation_batches
                SET status = ?, synced_items = ?, failed_items = ?, remote_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    "remote_synced" if failed_total == 0 else "remote_failed",
                    synced_total,
                    failed_total,
                    None if failed_total == 0 else result.message,
                    _utc_now_iso(),
                    batch_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        final_data = self.get_batch(batch_id)
        return {
            **final_data,
            "label_print_payload": build_label_print_payload(final_data["batch"], final_data["items"]),
            "tsv_by_sheet": final_data["batch"].get("tsv_by_sheet") or {},
            "remote_result": result.model_dump(),
        }

    def list_batches(self, limit: int = 30) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM preservation_batches ORDER BY created_at DESC LIMIT ?",
                (max(1, min(200, int(limit))),),
            ).fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                out.append(
                    {
                        "id": r["id"],
                        "connector_id": r["connector_id"],
                        "source_module": r["source_module"],
                        "status": r["status"],
                        "total_items": int(r["total_items"] or 0),
                        "synced_items": int(r["synced_items"] or 0),
                        "failed_items": int(r["failed_items"] or 0),
                        "print_status": r["print_status"],
                        "remote_error": r["remote_error"],
                        "tsv_by_sheet": json.loads(r["tsv_by_sheet_json"] or "{}"),
                        "created_at": r["created_at"],
                        "updated_at": r["updated_at"],
                    }
                )
            return out
        finally:
            conn.close()

    def get_batch(self, batch_id: str) -> Dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM preservation_batches WHERE id = ?", (batch_id,)).fetchone()
            if row is None:
                raise KeyError(f"保藏批次不存在: {batch_id}")
            item_rows = conn.execute(
                "SELECT * FROM preservation_batch_items WHERE batch_id = ? ORDER BY created_at ASC, rowid ASC",
                (batch_id,),
            ).fetchall()
            batch_dict = {
                "id": row["id"],
                "connector_id": row["connector_id"],
                "source_module": row["source_module"],
                "status": row["status"],
                "total_items": int(row["total_items"] or 0),
                "synced_items": int(row["synced_items"] or 0),
                "failed_items": int(row["failed_items"] or 0),
                "print_status": row["print_status"],
                "remote_error": row["remote_error"],
                "tsv_by_sheet": json.loads(row["tsv_by_sheet_json"] or "{}"),
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }
            items_list: List[Dict[str, Any]] = []
            for it in item_rows:
                meta_obj = json.loads(it["metadata_json"] or "{}")
                slot_info = serial_to_box_location(str(it["genus_code"]), int(it["serial_number"]))
                it_keys = set(it.keys())
                items_list.append(
                    {
                        "id": it["id"],
                        "batch_id": it["batch_id"],
                        "record_id": it["record_id"],
                        "sample_code": it["sample_code"],
                        "source_flag": it["source_flag"],
                        "genus_code": it["genus_code"],
                        "sheet_name": it["sheet_name"],
                        "serial_number": int(it["serial_number"]),
                        "species_cn": it["species_cn"] or "",
                        "species_latin": it["species_latin"] or "",
                        "box_id": it["box_id"],
                        "position": it["position"],
                        "tube_slots": slot_info["tube_slots"],
                        "target_excel_row": it["target_excel_row"],
                        "is_gap_fill": bool(it["is_gap_fill"]),
                        "storage_date": it["storage_date"] or "",
                        "original_code": it["original_code"] or "",
                        "country": (it["country"] or "") if "country" in it_keys else "",
                        "source": it["source"] or "",
                        "host": it["host"] or "",
                        "sequence": it["sequence"] or "",
                        "metadata": meta_obj,
                        "local_status": it["local_status"],
                        "remote_status": it["remote_status"],
                        "print_status": it["print_status"],
                        "error_message": it["error_message"],
                    }
                )
            return {"batch": batch_dict, "items": items_list}
        finally:
            conn.close()

    def get_batch_print_payload(self, batch_id: str) -> Dict[str, Any]:
        data = self.get_batch(batch_id)
        return build_label_print_payload(data["batch"], data["items"])

    def preview_claim_legacy_to_freezer(
        self,
        freezer_id: str,
        shelf_id: str,
        cabinet_id: str,
        *,
        genus_code: Optional[str] = None,
        rename_cabinet: bool = True,
    ) -> Dict[str, Any]:
        """只读预览属码架存量无物理坐标菌株的认领方案。"""
        conn = self._connect()
        try:
            return preview_claim_legacy_records(
                conn,
                freezer_id,
                shelf_id,
                cabinet_id,
                genus_code=genus_code,
                rename_cabinet=rename_cabinet,
            )
        finally:
            conn.close()

    def commit_claim_legacy_to_freezer(
        self,
        freezer_id: str,
        shelf_id: str,
        cabinet_id: str,
        *,
        genus_code: Optional[str] = None,
        rename_cabinet: bool = True,
    ) -> Dict[str, Any]:
        """原子将无物理坐标存量菌株认领并绑定至目标冰箱属码架。"""
        conn = self._connect()
        try:
            return commit_claim_legacy_records(
                conn,
                freezer_id,
                shelf_id,
                cabinet_id,
                genus_code=genus_code,
                rename_cabinet=rename_cabinet,
            )
        finally:
            conn.close()

    def preview_move_boxes(
        self,
        moves: Sequence[Dict[str, Any]],
        *,
        mode: str = "move",
    ) -> Dict[str, Any]:
        """只读预检单盒或多盒冻存盒挪盒及互换位置方案。"""
        conn = self._connect()
        try:
            return preview_move_boxes(conn, moves, mode=mode)
        finally:
            conn.close()

    def commit_move_boxes(
        self,
        moves: Sequence[Dict[str, Any]],
        *,
        mode: str = "move",
    ) -> Dict[str, Any]:
        """在单事务内原子执行单盒/多盒挪盒或位置互换。"""
        conn = self._connect()
        try:
            return commit_move_boxes(conn, moves, mode=mode)
        finally:
            conn.close()
