# -*- coding: utf-8 -*-
"""
菌毒种库干湿基因组桥接引擎 (`BiobankGenomicBridge`)：
- 跨 strain.db / sequences.db / annotation.db / phage_discovery.db / phage_structure.db 聚合样本测序与分析就绪度
- 汇总配型谱关联噬菌体与宿主的双边测序覆盖与可关联配对统计
- 导出标准化「干湿联动特征宽表」(JSON / TSV / CSV)
"""
from __future__ import annotations

import csv
import io
import json
import logging
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from .matching_store import MatchingStore

logger = logging.getLogger(__name__)

_WGS_TYPE_TOKENS = frozenset({"wgs", "complete", "complete genome", "whole genome", "genome"})

WET_DRY_COLUMNS: Tuple[str, ...] = (
    "phage_sample_id",
    "phage_name",
    "phage_has_wgs",
    "phage_morphotype",
    "phage_lifestyle",
    "phage_checkv_completeness",
    "host_strain_id",
    "host_name",
    "host_species",
    "host_has_wgs",
    "host_defense_count",
    "lysis_score",
    "spot_grade",
    "eop",
    "growth_inhibition_pct",
    "auc_ratio",
    "moi",
)


def _safe_json_loads(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw or not isinstance(raw, str):
        return {}
    try:
        loaded = json.loads(raw)
        return loaded if isinstance(loaded, dict) else {}
    except Exception as exc:
        logger.debug("解析基因组任务 JSON 失败: %s", exc)
        return {}


def _compute_gc(seq: str) -> Optional[float]:
    cleaned = re.sub(r"\s+", "", seq or "").upper()
    if not cleaned:
        return None
    atgc = sum(1 for ch in cleaned if ch in {"A", "T", "U", "G", "C"})
    if atgc == 0:
        return None
    gc = sum(1 for ch in cleaned if ch in {"G", "C"})
    return round((gc / atgc) * 100.0, 2)


def _is_wgs_seq_type(seq_type: Optional[str]) -> bool:
    if not seq_type:
        return False
    return seq_type.strip().lower() in _WGS_TYPE_TOKENS


class BiobankGenomicBridge:
    """干湿结合基因组就绪度聚合与特征宽表导出服务。"""

    def __init__(
        self,
        strain_db_path: Optional[str | Path] = None,
        seq_db_path: Optional[str | Path] = None,
        annotation_db_path: Optional[str | Path] = None,
        phage_discovery_db_path: Optional[str | Path] = None,
        phage_structure_db_path: Optional[str | Path] = None,
        assembly_db_path: Optional[str | Path] = None,
    ) -> None:
        from ...db_paths import resolve_db_path, resolve_default_db_path

        self.strain_db_path = Path(strain_db_path) if strain_db_path is not None else resolve_default_db_path()
        self.seq_db_path = Path(seq_db_path) if seq_db_path is not None else resolve_db_path("sequences.db")
        self.annotation_db_path = (
            Path(annotation_db_path) if annotation_db_path is not None else resolve_db_path("annotation.db", migrate_legacy=False)
        )
        self.phage_discovery_db_path = (
            Path(phage_discovery_db_path)
            if phage_discovery_db_path is not None
            else resolve_db_path("phage_discovery.db", migrate_legacy=False)
        )
        self.phage_structure_db_path = (
            Path(phage_structure_db_path)
            if phage_structure_db_path is not None
            else resolve_db_path("phage_structure.db", migrate_legacy=False)
        )
        self.assembly_db_path = (
            Path(assembly_db_path)
            if assembly_db_path is not None
            else resolve_db_path("assembly.db", migrate_legacy=False)
        )

    @staticmethod
    def _query_existing_db(
        db_path: Path,
        table_name: str,
        sql: str,
        params: Sequence[Any],
    ) -> List[sqlite3.Row]:
        if not db_path.is_file():
            return []
        try:
            with closing(sqlite3.connect(db_path)) as conn:
                conn.row_factory = sqlite3.Row
                has_tbl = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (table_name,),
                ).fetchone()
                if not has_tbl:
                    return []
                return conn.execute(sql, tuple(params)).fetchall()
        except Exception as exc:
            logger.warning("读取数据库 %s (%s) 失败: %s", db_path, table_name, exc)
            return []

    def _fetch_records_map(self, sample_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        out: Dict[str, Dict[str, Any]] = {}
        for idx in range(0, len(sample_ids), 500):
            chunk = sample_ids[idx : idx + 500]
            placeholders = ", ".join(["?"] * len(chunk))
            rows = self._query_existing_db(
                self.strain_db_path,
                "records",
                f"SELECT id, name, species, sample_type, sequence_type, sequence FROM records WHERE id IN ({placeholders})",
                chunk,
            )
            for row in rows:
                out[str(row["id"])] = dict(row)
        return out

    def _fetch_sequences_map(self, sample_ids: Sequence[str]) -> Dict[str, List[Dict[str, Any]]]:
        out: Dict[str, List[Dict[str, Any]]] = {}
        for idx in range(0, len(sample_ids), 500):
            chunk = sample_ids[idx : idx + 500]
            placeholders = ", ".join(["?"] * len(chunk))
            rows = self._query_existing_db(
                self.seq_db_path,
                "sequences",
                f"""
                SELECT id, sample_id, seq_type, title, seq_len, gc_content, sequence
                FROM sequences
                WHERE sample_id IN ({placeholders})
                """,
                chunk,
            )
            for row in rows:
                out.setdefault(str(row["sample_id"]), []).append(dict(row))
        return out

    def _fetch_latest_links_map(self, sample_ids: Sequence[str]) -> Dict[str, Dict[str, Dict[str, Any]]]:
        out: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for idx in range(0, len(sample_ids), 500):
            chunk = sample_ids[idx : idx + 500]
            placeholders = ", ".join(["?"] * len(chunk))
            rows = self._query_existing_db(
                self.strain_db_path,
                "sample_analysis_links",
                f"""
                SELECT id, sample_id, module, task_id, task_name, status, summary_json, result_path, created_at, updated_at
                FROM sample_analysis_links
                WHERE sample_id IN ({placeholders})
                ORDER BY updated_at DESC, created_at DESC
                """,
                chunk,
            )
            for row in rows:
                sid = str(row["sample_id"])
                mod = str(row["module"])
                mod_map = out.setdefault(sid, {})
                if mod not in mod_map:
                    mod_map[mod] = dict(row)
        return out

    def _fetch_module_task_details(
        self,
        links_map: Mapping[str, Mapping[str, Mapping[str, Any]]],
    ) -> Dict[str, Dict[str, Dict[str, Any]]]:
        task_ids_by_mod: Dict[str, List[str]] = {
            "annotation": [],
            "phage_structure": [],
            "phage_discovery": [],
        }
        for mod_map in links_map.values():
            for mod, link in mod_map.items():
                if mod in task_ids_by_mod and link.get("task_id"):
                    task_ids_by_mod[mod].append(str(link["task_id"]))

        details: Dict[str, Dict[str, Dict[str, Any]]] = {
            "annotation": {},
            "phage_structure": {},
            "phage_discovery": {},
        }
        specs = (
            ("annotation", self.annotation_db_path, "annotation_tasks"),
            ("phage_structure", self.phage_structure_db_path, "phage_structure_tasks"),
            ("phage_discovery", self.phage_discovery_db_path, "phage_scan_tasks"),
        )
        for mod, db_path, table_name in specs:
            ids = sorted(set(task_ids_by_mod[mod]))
            for idx in range(0, len(ids), 500):
                chunk = ids[idx : idx + 500]
                placeholders = ", ".join(["?"] * len(chunk))
                rows = self._query_existing_db(
                    db_path,
                    table_name,
                    f"SELECT * FROM {table_name} WHERE task_id IN ({placeholders})",
                    chunk,
                )
                for row in rows:
                    details[mod][str(row["task_id"])] = dict(row)
        return details

    @staticmethod
    def _summarize_annotation_link(link: Mapping[str, Any], task_row: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
        link_summary = _safe_json_loads(link.get("summary_json"))
        task_summary = _safe_json_loads(task_row.get("summary_json")) if task_row else {}
        safety = _safe_json_loads(task_row.get("safety_audit_json")) if task_row else {}
        checkv = _safe_json_loads(task_row.get("checkv_json")) if task_row else {}
        raw_primary = checkv.get("primary")
        primary_cv: Dict[str, Any] = raw_primary if isinstance(raw_primary, dict) else {}
        raw_la = safety.get("lifestyle_assessment")
        la: Dict[str, Any] = raw_la if isinstance(raw_la, dict) else {}

        merged = {**task_summary, **link_summary}
        defense_hits = safety.get("host_defense_hits")
        defense_count = merged.get("defense_count")
        if defense_count is None and isinstance(defense_hits, list):
            defense_count = len(defense_hits)
        anti_defense_hits = safety.get("anti_defense_systems")

        return {
            "task_id": link.get("task_id"),
            "task_name": (task_row or {}).get("task_name") or link.get("task_name"),
            "status": (task_row or {}).get("status") or link.get("status"),
            "checkv_quality": merged.get("checkv_quality") or primary_cv.get("checkv_quality"),
            "checkv_completeness": merged.get("checkv_completeness") or primary_cv.get("completeness"),
            "checkv_contamination": merged.get("checkv_contamination") or primary_cv.get("contamination"),
            "lifestyle": merged.get("lifestyle") or la.get("lifestyle"),
            "lifestyle_confidence": merged.get("lifestyle_confidence") or la.get("confidence"),
            "defense_count": defense_count,
            "anti_defense_count": len(anti_defense_hits) if isinstance(anti_defense_hits, list) else None,
            "updated_at": link.get("updated_at"),
        }

    @staticmethod
    def _summarize_structure_link(link: Mapping[str, Any], task_row: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
        link_summary = _safe_json_loads(link.get("summary_json"))
        task_summary = _safe_json_loads(task_row.get("summary_json")) if task_row else {}
        merged = {**task_summary, **link_summary}
        return {
            "task_id": link.get("task_id"),
            "task_name": (task_row or {}).get("task_name") or link.get("task_name"),
            "status": (task_row or {}).get("status") or link.get("status"),
            "morphotype": merged.get("primary_morphotype") or merged.get("morphotype"),
            "morphotype_cn": merged.get("primary_morphotype_cn"),
            "confidence": merged.get("primary_confidence"),
            "estimated_tail_length_nm": merged.get("estimated_tail_length_nm"),
            "updated_at": link.get("updated_at"),
        }

    @staticmethod
    def _summarize_discovery_link(link: Mapping[str, Any], task_row: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
        link_summary = _safe_json_loads(link.get("summary_json"))
        task_summary = _safe_json_loads(task_row.get("summary_json")) if task_row else {}
        merged = {**task_summary, **link_summary}
        return {
            "task_id": link.get("task_id"),
            "task_name": (task_row or {}).get("task_name") or link.get("task_name"),
            "status": (task_row or {}).get("status") or link.get("status"),
            "region_count": merged.get("region_count"),
            "raw_region_count": merged.get("raw_region_count"),
            "updated_at": link.get("updated_at"),
        }

    def get_genomic_readiness(self, sample_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        """聚合每个样本的测序状态、长度、GC含量、多模块最新分析摘要与就绪等级。"""
        unique_ids = sorted({str(sid).strip() for sid in sample_ids if sid and str(sid).strip()})
        if not unique_ids:
            return {}

        records_map = self._fetch_records_map(unique_ids)
        seqs_map = self._fetch_sequences_map(unique_ids)
        links_map = self._fetch_latest_links_map(unique_ids)
        task_details = self._fetch_module_task_details(links_map)

        result: Dict[str, Dict[str, Any]] = {}
        for sid in unique_ids:
            rec = records_map.get(sid, {})
            seq_rows = seqs_map.get(sid, [])
            rec_seq = str(rec.get("sequence") or "").strip()

            sequence_count = len(seq_rows)
            has_wgs = False
            seq_len: Optional[int] = None
            gc_content: Optional[float] = None

            if seq_rows:
                best_seq = max(seq_rows, key=lambda r: (1 if _is_wgs_seq_type(r.get("seq_type")) else 0, int(r.get("seq_len") or 0)))
                seq_len = int(best_seq.get("seq_len") or 0) or None
                gc_content = best_seq.get("gc_content")
                if gc_content is None and best_seq.get("sequence"):
                    gc_content = _compute_gc(str(best_seq["sequence"]))
                has_wgs = any(_is_wgs_seq_type(r.get("seq_type")) for r in seq_rows) or _is_wgs_seq_type(rec.get("sequence_type"))
            elif rec_seq:
                sequence_count = 1
                cleaned = re.sub(r"\s+", "", rec_seq)
                seq_len = len(cleaned)
                gc_content = _compute_gc(cleaned)
                has_wgs = _is_wgs_seq_type(rec.get("sequence_type"))

            analysis_links: Dict[str, Any] = {}
            for mod, link in links_map.get(sid, {}).items():
                tid = str(link.get("task_id") or "")
                if mod == "annotation":
                    analysis_links[mod] = self._summarize_annotation_link(link, task_details["annotation"].get(tid))
                elif mod == "phage_structure":
                    analysis_links[mod] = self._summarize_structure_link(link, task_details["phage_structure"].get(tid))
                elif mod == "phage_discovery":
                    analysis_links[mod] = self._summarize_discovery_link(link, task_details["phage_discovery"].get(tid))
                else:
                    analysis_links[mod] = {
                        "task_id": tid,
                        "task_name": link.get("task_name"),
                        "status": link.get("status"),
                        "summary": _safe_json_loads(link.get("summary_json")),
                        "updated_at": link.get("updated_at"),
                    }

            if sequence_count == 0:
                readiness_level = "unsequenced"
            elif analysis_links:
                readiness_level = "full"
            else:
                readiness_level = "sequence_only"

            result[sid] = {
                "sample_id": sid,
                "sequence_count": sequence_count,
                "has_wgs": has_wgs,
                "seq_len": seq_len,
                "gc_content": gc_content,
                "analysis_links": analysis_links,
                "readiness_level": readiness_level,
            }
        return result

    def get_panel_genomic_bridge(
        self,
        panel_id: Optional[str] = None,
        host_species: Optional[str] = None,
    ) -> Dict[str, Any]:
        """汇总配型谱内全部噬菌体与宿主的基因组就绪情况及可关联配对统计（支持按宿主种属筛选）。"""
        from .matching_analytics import filter_assays_by_host_species

        store = MatchingStore(db_path=self.strain_db_path)
        all_assays = store.list_assays(panel_id=panel_id, limit=50000)
        cleaned_species, assays = filter_assays_by_host_species(all_assays, host_species)
        if not assays:
            return {
                "panel_id": panel_id,
                "host_species": cleaned_species,
                "phages": [],
                "hosts": [],
                "summary": {
                    "total_phages": 0,
                    "sequenced_phages": 0,
                    "full_ready_phages": 0,
                    "total_hosts": 0,
                    "sequenced_hosts": 0,
                    "full_ready_hosts": 0,
                    "total_pairs": 0,
                    "both_sequenced_pairs": 0,
                    "linkable_pairs": 0,
                    "both_full_pairs": 0,
                    "total_assays": 0,
                },
            }

        linked_ids: List[str] = []
        phage_entries: Dict[str, Dict[str, Any]] = {}
        host_entries: Dict[str, Dict[str, Any]] = {}
        unique_pairs: set[Tuple[str, str]] = set()

        for assay in assays:
            pid = str(assay["phage_sample_id"])
            p_name = str(assay.get("phage_name") or (pid[4:] if pid.startswith("ext:") else pid))
            p_linked = bool(pid) and not pid.startswith("ext:")
            if p_linked:
                linked_ids.append(pid)
            phage_entries.setdefault(
                pid,
                {"phage_sample_id": pid, "phage_name": p_name, "is_linked": p_linked},
            )

            h_name = str(assay["host_name"]).strip()
            hid = str(assay.get("host_strain_id") or "").strip()
            h_linked = bool(hid) and not hid.startswith("ext:")
            if h_linked:
                linked_ids.append(hid)
            if h_name not in host_entries or (h_linked and not host_entries[h_name]["is_linked"]):
                host_entries[h_name] = {
                    "host_strain_id": hid or None,
                    "host_name": h_name,
                    "host_species": assay.get("host_species"),
                    "is_linked": h_linked,
                }
            unique_pairs.add((pid, h_name))

        readiness = self.get_genomic_readiness(linked_ids)

        phages_out: List[Dict[str, Any]] = []
        for pid, meta in sorted(phage_entries.items(), key=lambda kv: kv[1]["phage_name"]):
            r_info = readiness.get(pid) if meta["is_linked"] else None
            phages_out.append(
                {
                    **meta,
                    "sequence_count": r_info["sequence_count"] if r_info else 0,
                    "has_wgs": r_info["has_wgs"] if r_info else False,
                    "seq_len": r_info["seq_len"] if r_info else None,
                    "gc_content": r_info["gc_content"] if r_info else None,
                    "analysis_links": r_info["analysis_links"] if r_info else {},
                    "readiness_level": r_info["readiness_level"] if r_info else "unsequenced",
                }
            )

        hosts_out: List[Dict[str, Any]] = []
        for _h_name, meta in sorted(host_entries.items(), key=lambda kv: kv[0]):
            hid = str(meta.get("host_strain_id") or "")
            r_info = readiness.get(hid) if meta["is_linked"] else None
            hosts_out.append(
                {
                    **meta,
                    "sequence_count": r_info["sequence_count"] if r_info else 0,
                    "has_wgs": r_info["has_wgs"] if r_info else False,
                    "seq_len": r_info["seq_len"] if r_info else None,
                    "gc_content": r_info["gc_content"] if r_info else None,
                    "analysis_links": r_info["analysis_links"] if r_info else {},
                    "readiness_level": r_info["readiness_level"] if r_info else "unsequenced",
                }
            )

        phage_r_map = {p["phage_sample_id"]: p for p in phages_out}
        host_r_map = {h["host_name"]: h for h in hosts_out}
        both_seq = 0
        both_full = 0
        for pid, h_name in unique_pairs:
            pr = phage_r_map.get(pid, {})
            hr = host_r_map.get(h_name, {})
            if int(pr.get("sequence_count") or 0) > 0 and int(hr.get("sequence_count") or 0) > 0:
                both_seq += 1
            if pr.get("readiness_level") == "full" and hr.get("readiness_level") == "full":
                both_full += 1

        return {
            "panel_id": panel_id,
            "host_species": cleaned_species,
            "phages": phages_out,
            "hosts": hosts_out,
            "summary": {
                "total_phages": len(phages_out),
                "sequenced_phages": sum(1 for p in phages_out if p["sequence_count"] > 0),
                "full_ready_phages": sum(1 for p in phages_out if p["readiness_level"] == "full"),
                "total_hosts": len(hosts_out),
                "sequenced_hosts": sum(1 for h in hosts_out if h["sequence_count"] > 0),
                "full_ready_hosts": sum(1 for h in hosts_out if h["readiness_level"] == "full"),
                "total_pairs": len(unique_pairs),
                "both_sequenced_pairs": both_seq,
                "linkable_pairs": both_seq,
                "both_full_pairs": both_full,
                "total_assays": len(assays),
            },
        }

    def export_wet_dry_dataset(
        self,
        panel_id: Optional[str] = None,
        fmt: str = "json",
    ) -> Dict[str, Any]:
        """生成标准干湿联动特征宽表，支持 json / csv / tsv 三种导出格式。"""
        clean_fmt = (fmt or "json").strip().lower()
        if clean_fmt not in {"json", "csv", "tsv"}:
            raise ValueError(f"不支持的导出格式: {fmt}")

        store = MatchingStore(db_path=self.strain_db_path)
        assays = store.list_assays(panel_id=panel_id, limit=50000)

        sample_ids: List[str] = []
        for a in assays:
            pid = str(a["phage_sample_id"] or "").strip()
            hid = str(a.get("host_strain_id") or "").strip()
            if pid and not pid.startswith("ext:"):
                sample_ids.append(pid)
            if hid and not hid.startswith("ext:"):
                sample_ids.append(hid)

        readiness = self.get_genomic_readiness(sample_ids)
        records_map = self._fetch_records_map(sorted(set(sample_ids)))

        rows: List[Dict[str, Any]] = []
        for a in assays:
            pid = str(a["phage_sample_id"] or "")
            hid = str(a.get("host_strain_id") or "")
            p_ready = readiness.get(pid, {})
            h_ready = readiness.get(hid, {})
            p_links = p_ready.get("analysis_links") or {}
            h_links = h_ready.get("analysis_links") or {}

            p_anno = p_links.get("annotation") or {}
            p_struct = p_links.get("phage_structure") or {}
            h_anno = h_links.get("annotation") or {}

            p_rec = records_map.get(pid, {})
            h_rec = records_map.get(hid, {})

            rows.append(
                {
                    "phage_sample_id": pid,
                    "phage_name": a.get("phage_name") or p_rec.get("name") or (pid[4:] if pid.startswith("ext:") else pid),
                    "phage_has_wgs": bool(p_ready.get("has_wgs", False)),
                    "phage_morphotype": p_struct.get("morphotype"),
                    "phage_lifestyle": p_anno.get("lifestyle"),
                    "phage_checkv_completeness": p_anno.get("checkv_completeness"),
                    "host_strain_id": hid or None,
                    "host_name": a.get("host_name"),
                    "host_species": a.get("host_species") or h_rec.get("species"),
                    "host_has_wgs": bool(h_ready.get("has_wgs", False)),
                    "host_defense_count": h_anno.get("defense_count"),
                    "lysis_score": a.get("lysis_score"),
                    "spot_grade": a.get("spot_grade"),
                    "eop": a.get("eop"),
                    "growth_inhibition_pct": a.get("growth_inhibition_pct"),
                    "auc_ratio": a.get("auc_ratio"),
                    "moi": a.get("moi"),
                }
            )

        payload: Dict[str, Any] = {
            "panel_id": panel_id,
            "format": clean_fmt,
            "count": len(rows),
            "columns": list(WET_DRY_COLUMNS),
            "rows": rows,
        }
        if clean_fmt in {"csv", "tsv"}:
            delim = "," if clean_fmt == "csv" else "\t"
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=list(WET_DRY_COLUMNS), delimiter=delim, lineterminator="\n")
            writer.writeheader()
            for r in rows:
                writer.writerow(r)
            payload["content"] = buf.getvalue()
        return payload

    def scan_link_candidates(self) -> Dict[str, Any]:
        """自动嗅探 annotation / phage_structure / sequences 中尚未关联至台账 records 的任务候选。"""
        if not self.strain_db_path.is_file():
            return {"candidates": [], "total_candidates": 0, "existing_links": 0}

        rec_rows = self._query_existing_db(
            self.strain_db_path,
            "records",
            "SELECT id, name, sample_code, strain, sample_type, metadata FROM records",
            [],
        )
        link_rows = self._query_existing_db(
            self.strain_db_path,
            "sample_analysis_links",
            "SELECT sample_id, module, task_id FROM sample_analysis_links",
            [],
        )
        existing_pairs = {(str(r["sample_id"]), str(r["module"]), str(r["task_id"])) for r in link_rows}

        # 构建长于 3 字符的样本标识符反向索引（仅收录唯一可辨识标识）
        token_to_sample: Dict[str, Dict[str, Any]] = {}
        ambiguous_tokens: set[str] = set()
        for row in rec_rows:
            meta = _safe_json_loads(row["metadata"])
            tokens = {
                str(row["sample_code"] or "").strip(),
                str(row["name"] or "").strip(),
                str(row["strain"] or "").strip(),
                str(meta.get("originalCode") or "").strip(),
                str(meta.get("phageOriginalCode") or "").strip(),
            }
            for tok in tokens:
                clean = tok.upper()
                if len(clean) < 3 or clean.startswith("EXT:"):
                    continue
                if clean in ambiguous_tokens:
                    continue
                if clean in token_to_sample and token_to_sample[clean]["id"] != str(row["id"]):
                    del token_to_sample[clean]
                    ambiguous_tokens.add(clean)
                    continue
                token_to_sample[clean] = {
                    "id": str(row["id"]),
                    "name": str(row["name"] or row["id"]),
                    "sample_code": str(row["sample_code"] or row["name"] or row["id"]),
                    "sample_type": str(row["sample_type"] or ""),
                }

        ordered_tokens = sorted(token_to_sample.keys(), key=lambda t: (-len(t), t))
        candidates: List[Dict[str, Any]] = []
        seen_cand: set[Tuple[str, str, str]] = set()

        for task in self._collect_completed_tasks(module_filter=None, per_module_limit=500):
            mod = str(task["module"])
            tid = str(task["task_id"])
            tname = str(task["task_name"] or "").strip()
            t_upper = tname.upper()
            matched_tok = next((tok for tok in ordered_tokens if self._token_in_task_name(tok, t_upper)), None)
            if not matched_tok:
                continue
            sample = token_to_sample[matched_tok]
            key = (sample["id"], mod, tid)
            if key in existing_pairs or key in seen_cand:
                continue
            seen_cand.add(key)
            candidates.append(
                {
                    "sample_id": sample["id"],
                    "sample_code": sample["sample_code"],
                    "sample_name": sample["name"],
                    "sample_type": sample["sample_type"],
                    "module": mod,
                    "task_id": tid,
                    "task_name": tname,
                    "matched_token": matched_tok,
                    "summary": task.get("summary") or {},
                }
            )

        return {
            "candidates": candidates,
            "total_candidates": len(candidates),
            "existing_links": len(existing_pairs),
        }

    @staticmethod
    def _token_in_task_name(token_upper: str, task_name_upper: str) -> bool:
        if not token_upper or not task_name_upper:
            return False
        if token_upper == task_name_upper:
            return True
        idx = task_name_upper.find(token_upper)
        if idx < 0:
            return False
        left_ok = idx == 0 or not task_name_upper[idx - 1].isalnum()
        end = idx + len(token_upper)
        right_ok = end == len(task_name_upper) or not task_name_upper[end].isalnum()
        return left_ok and right_ok

    def _collect_completed_tasks(
        self,
        *,
        module_filter: Optional[str],
        per_module_limit: int,
    ) -> List[Dict[str, Any]]:
        """从 annotation / phage_structure / phage_discovery / assembly 统一汇集已完成任务（兼容精简表结构）。"""
        clean_mod = (module_filter or "").strip().lower() or None
        lim = max(1, int(per_module_limit))
        items: List[Dict[str, Any]] = []

        def _row_val(row: sqlite3.Row, col: str, default: Any = None) -> Any:
            return row[col] if col in row.keys() else default

        sources: Tuple[Tuple[str, Path, str, str, str, str, str], ...] = (
            ("annotation", self.annotation_db_path, "annotation_tasks", "task_id", "task_name", "sample_type", "summary_json"),
            ("phage_structure", self.phage_structure_db_path, "phage_structure_tasks", "task_id", "task_name", "", "summary_json"),
            ("phage_discovery", self.phage_discovery_db_path, "phage_scan_tasks", "task_id", "task_name", "", "summary_json"),
            ("assembly", self.assembly_db_path, "assembly_tasks", "id", "name", "sample_type", "results"),
        )
        default_types = {"phage_structure": "PHAGE", "phage_discovery": "BACTERIA"}

        for mod, db_path, tbl, id_col, name_col, type_col, sum_col in sources:
            if clean_mod not in (None, mod):
                continue
            rows = self._query_existing_db(db_path, tbl, f"SELECT * FROM {tbl} WHERE status = 'completed'", [])
            mod_items: List[Dict[str, Any]] = []
            for row in rows:
                tid = str(_row_val(row, id_col, "") or "").strip()
                if not tid:
                    continue
                stype = str(_row_val(row, type_col, "") or "").strip() if type_col else default_types.get(mod, "")
                mod_items.append(
                    {
                        "module": mod,
                        "task_id": tid,
                        "task_name": str(_row_val(row, name_col, "") or tid),
                        "sample_type": stype,
                        "updated_at": _row_val(row, "updated_at") or _row_val(row, "created_at"),
                        "summary": _safe_json_loads(_row_val(row, sum_col)),
                    }
                )
            mod_items.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)
            items.extend(mod_items[:lim])

        return items

    def _extract_sample_tokens(self, sample_id: str) -> List[str]:
        rows = self._query_existing_db(
            self.strain_db_path,
            "records",
            "SELECT id, name, sample_code, strain, accession, metadata FROM records WHERE id = ?",
            [sample_id],
        )
        if not rows:
            return []
        row = rows[0]
        meta = _safe_json_loads(row["metadata"])
        raw_tokens = [
            str(row["sample_code"] or "").strip(),
            str(row["strain"] or "").strip(),
            str(meta.get("originalCode") or "").strip(),
            str(meta.get("phageOriginalCode") or "").strip(),
            str(row["name"] or "").strip(),
            str(row["accession"] or "").strip(),
        ]
        seen: set[str] = set()
        tokens: List[str] = []
        for tok in raw_tokens:
            up = tok.upper()
            if len(up) >= 2 and not up.startswith("EXT:") and up not in seen:
                seen.add(up)
                tokens.append(up)
        return tokens

    def _score_task_for_sample(self, task_name: str, sample_tokens: Sequence[str]) -> int:
        if not sample_tokens or not task_name:
            return 0
        t_up = task_name.upper()
        best = 0
        for tok in sample_tokens:
            if t_up == tok:
                best = max(best, 100 + len(tok))
            elif self._token_in_task_name(tok, t_up):
                best = max(best, 70 + len(tok))
            elif len(tok) >= 3 and tok in t_up:
                best = max(best, 35 + len(tok))
        return best

    def apply_link_candidates(
        self,
        links: Sequence[Mapping[str, Any]],
        *,
        refresh_features: bool = False,
    ) -> Dict[str, Any]:
        """将确认的样本-任务关联批量幂等写入 sample_analysis_links（统一经 StrainDBManager 触发云同步）。"""
        if not links or not self.strain_db_path.is_file():
            return {"linked_count": 0, "skipped_count": len(links)}

        from ...strain_db import StrainDBManager

        mgr = StrainDBManager(str(self.strain_db_path))
        linked = 0
        skipped = 0
        touched_feature_samples: set[str] = set()
        for item in links:
            sid = str(item.get("sample_id") or "").strip()
            mod = str(item.get("module") or "").strip().lower()
            tid = str(item.get("task_id") or "").strip()
            tname = str(item.get("task_name") or "").strip()
            if not (sid and mod and tid):
                skipped += 1
                continue
            saved = mgr.upsert_analysis_link(
                {
                    "sample_id": sid,
                    "module": mod,
                    "task_id": tid,
                    "task_name": tname or tid,
                    "status": str(item.get("status") or "completed"),
                    "summary": item.get("summary") if isinstance(item.get("summary"), dict) else {},
                    "result_path": str(item.get("result_path") or ""),
                }
            )
            if saved is not None:
                linked += 1
                if mod in {"annotation", "phage_structure"}:
                    touched_feature_samples.add(sid)
            else:
                skipped += 1

        if refresh_features and touched_feature_samples:
            try:
                from .genomic_features import GenomicFeatureService

                feat_svc = GenomicFeatureService(bridge=self)
                for sid in touched_feature_samples:
                    feat_svc.refresh_sample_feature(sid)
            except Exception as exc:
                logger.debug("批量关联后增量刷新单样本基因组特征失败（已忽略）: %s", exc)
        return {"linked_count": linked, "skipped_count": skipped}

    def list_linkable_tasks(
        self,
        limit: int = 200,
        *,
        module: Optional[str] = None,
        sample_id: Optional[str] = None,
        query: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """列出各生信模块已完成任务、当前样本关联详情，并在指定 sample_id 时按编号匹配度置顶推荐。"""
        linked_by_task: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        if self.strain_db_path.is_file():
            link_rows = self._query_existing_db(
                self.strain_db_path,
                "sample_analysis_links",
                """
                SELECT
                    l.sample_id, l.module, l.task_id,
                    r.sample_code, r.name, r.sample_type, r.species, r.strain, r.metadata
                FROM sample_analysis_links l
                LEFT JOIN records r ON r.id = l.sample_id
                """,
                [],
            )
            for row in link_rows:
                meta = _safe_json_loads(row["metadata"])
                orig = str(row["strain"] or meta.get("originalCode") or meta.get("phageOriginalCode") or "").strip()
                linked_by_task.setdefault((str(row["module"]), str(row["task_id"])), []).append(
                    {
                        "sample_id": str(row["sample_id"]),
                        "sample_code": str(row["sample_code"] or row["name"] or row["sample_id"]),
                        "name": str(row["name"] or row["sample_code"] or row["sample_id"]),
                        "sample_type": str(row["sample_type"] or ""),
                        "species": str(row["species"] or ""),
                        "original_code": orig,
                    }
                )

        clean_query = (query or "").strip().lower()
        sample_tokens = self._extract_sample_tokens(sample_id.strip()) if sample_id and sample_id.strip() else []
        raw_items = self._collect_completed_tasks(module_filter=module, per_module_limit=max(200, int(limit)))

        enriched: List[Dict[str, Any]] = []
        for task in raw_items:
            mod = str(task["module"])
            tid = str(task["task_id"])
            tname = str(task["task_name"])
            linked_samples = linked_by_task.get((mod, tid), [])
            if clean_query:
                hay = " ".join(
                    [
                        tname,
                        tid,
                        mod,
                        str(task.get("sample_type") or ""),
                        *[f"{s['sample_code']} {s['name']} {s['original_code']}" for s in linked_samples],
                    ]
                ).lower()
                if clean_query not in hay:
                    continue

            score = self._score_task_for_sample(tname, sample_tokens) if sample_tokens else 0
            enriched.append(
                {
                    **task,
                    "linked_sample_ids": [s["sample_id"] for s in linked_samples],
                    "linked_samples": linked_samples,
                    "match_score": score,
                    "recommended": score >= 70,
                }
            )

        if sample_tokens:
            enriched.sort(
                key=lambda x: (-int(x["match_score"]), str(x.get("updated_at") or "")),
                reverse=False,
            )
            # 保持同分内按 updated_at 降序
            enriched.sort(
                key=lambda x: (int(x["match_score"]), str(x.get("updated_at") or "")),
                reverse=True,
            )
        else:
            enriched.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=True)

        return enriched[: max(1, int(limit))]

    def bind_manual_link(
        self,
        *,
        sample_id: str,
        module: str,
        task_id: str,
        refresh_features: bool = False,
    ) -> Dict[str, Any]:
        """手动将指定库内样本绑定至已完成的基因组注释、结构分析、前噬菌体或组装任务。"""
        clean_sid = str(sample_id or "").strip()
        clean_mod = str(module or "").strip().lower()
        clean_tid = str(task_id or "").strip()
        supported_sources = {
            "annotation": (self.annotation_db_path, "annotation_tasks", "task_id", "task_name", "summary_json"),
            "phage_structure": (self.phage_structure_db_path, "phage_structure_tasks", "task_id", "task_name", "summary_json"),
            "phage_discovery": (self.phage_discovery_db_path, "phage_scan_tasks", "task_id", "task_name", "summary_json"),
            "assembly": (self.assembly_db_path, "assembly_tasks", "id", "name", "results"),
        }
        if clean_mod not in supported_sources:
            raise ValueError(
                f"不支持的任务模块: {module}，仅支持 annotation / phage_structure / phage_discovery / assembly"
            )
        if not clean_sid or not clean_tid:
            raise ValueError("sample_id 与 task_id 均不能为空")

        rec_rows = self._query_existing_db(
            self.strain_db_path,
            "records",
            "SELECT id, name, sample_code FROM records WHERE id = ?",
            [clean_sid],
        )
        if not rec_rows:
            raise LookupError(f"未找到库内样本: {clean_sid}")

        db_path, tbl_name, id_col, name_col, sum_col = supported_sources[clean_mod]
        task_rows = self._query_existing_db(
            db_path,
            tbl_name,
            f"SELECT {id_col} AS task_id, {name_col} AS task_name, status, {sum_col} AS summary_json FROM {tbl_name} WHERE {id_col} = ?",
            [clean_tid],
        )
        if not task_rows:
            raise LookupError(f"未找到分析任务: {clean_mod}/{clean_tid}")

        trow = task_rows[0]
        res = self.apply_link_candidates(
            [
                {
                    "sample_id": clean_sid,
                    "module": clean_mod,
                    "task_id": clean_tid,
                    "task_name": str(trow["task_name"] or clean_tid),
                    "summary": _safe_json_loads(trow["summary_json"]),
                }
            ],
            refresh_features=refresh_features,
        )
        return {
            "linked": res["linked_count"] > 0,
            "sample_id": clean_sid,
            "sample_code": str(rec_rows[0]["sample_code"] or rec_rows[0]["name"] or clean_sid),
            "module": clean_mod,
            "task_id": clean_tid,
            "task_name": str(trow["task_name"] or clean_tid),
        }

