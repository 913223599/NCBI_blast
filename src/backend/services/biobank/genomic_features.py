# -*- coding: utf-8 -*-
"""
菌毒种库基因组特征提取与增量缓存服务 (`GenomicFeatureService`):
- 优先从关联的 `phage_structure`（`structure_report.json`）提取高精度 RBP 尾丝/尾刺/受体结合蛋白，
  无结构任务时回退至 `annotation`（`ANNO.tsv` / `ANNO.faa`）按 PHROG/产品名规则提取；
- 从 `annotation.db` 的 `safety_audit_json` 提取宿主防御系统与噬菌体抗防御因子并经 `defense_compatibility` 归一化；
- 按 `source_signature` 增量缓存至 `strain.db` 的 `biobank_sample_genomic_features` 表，支持未建档独立任务按需抽取。
"""
from __future__ import annotations

import csv
import hashlib
import json
import logging
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from .defense_compatibility import (
    normalize_anti_defense_factor,
    normalize_defense_family,
)
from .genomic_bridge import BiobankGenomicBridge, _safe_json_loads
from .schema import ensure_biobank_schema

logger = logging.getLogger(__name__)

MIN_RBP_AA_LENGTH = 60

# 与 src/analysis/phage_structure/phrog_catalog.py 对齐的受体结合/尾部角色权重
_STRUCTURE_RBP_WEIGHTS: Dict[str, float] = {
    "TAIL_FIBER_RBP": 1.0,
    "DIT": 0.75,
    "FIBRITIN_COLLAR": 0.70,
    "TAIL_NEEDLE": 0.70,
    "BASEPLATE_MYO": 0.65,
}

_PRIMARY_RBP_RE = re.compile(
    r"(?:tail\s*fib(?:er|re)|tail\s*spike|tailspike|receptor[- ]binding|\brbp\b|"
    r"depolymerase|endosialidase|sialidase|adhesin|host\s+specificity|l-shaped\s+tail)",
    re.I,
)
_SECONDARY_RBP_RE = re.compile(
    r"(?:distal\s+tail|central\s+tail\s+fiber|tail\s+tip|tail\s+needle|"
    r"baseplate\s+(?:spike|wedge|hub)|fibritin|pre-neck\s+appendage|tail\s+appendage)",
    re.I,
)
_EXCLUDE_NON_RBP_RE = re.compile(
    r"(?:tape\s+measure|chaperone|sheath\b|terminator|adaptor|connector|portal|capsid|terminase|"
    r"holin|endolysin|tail\s*fib(?:er|re)\s+assembly|attachment\s+catalyst|rna\s+ligase)",
    re.I,
)


def _clean_aa_seq(raw_seq: str) -> str:
    return re.sub(r"[^A-Za-z]", "", raw_seq or "").upper()


def _parse_faa_file(faa_path: Path) -> Dict[str, Tuple[str, str]]:
    """解析蛋白 FASTA 文件，返回 {cds_id: (header_desc, aa_seq)}。"""
    if not faa_path.is_file():
        return {}
    records: Dict[str, Tuple[str, str]] = {}
    cur_id = ""
    cur_desc = ""
    buf: List[str] = []
    try:
        with faa_path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if not s:
                    continue
                if s.startswith(">"):
                    if cur_id and buf:
                        records[cur_id] = (cur_desc, _clean_aa_seq("".join(buf)))
                    parts = s[1:].strip().split(None, 1)
                    cur_id = parts[0] if parts else ""
                    cur_desc = parts[1].strip() if len(parts) > 1 else ""
                    buf = []
                else:
                    buf.append(s)
            if cur_id and buf:
                records[cur_id] = (cur_desc, _clean_aa_seq("".join(buf)))
    except OSError as exc:
        logger.warning("读取蛋白 FASTA 失败 (%s): %s", faa_path, exc)
    return records


def _parse_gbk_proteins(gbk_path: Path) -> Dict[str, Tuple[str, str]]:
    """当仅有 .gbk 产物时延迟导入 Biopython 抽取 CDS 氨基酸序列。"""
    if not gbk_path.is_file():
        return {}
    try:
        from Bio import SeqIO  # type: ignore[import-untyped]
    except Exception:
        return {}
    records: Dict[str, Tuple[str, str]] = {}
    try:
        for rec in SeqIO.parse(str(gbk_path), "genbank"):
            for feat in rec.features:
                if feat.type != "CDS":
                    continue
                qual = feat.qualifiers
                locus = str((qual.get("locus_tag") or qual.get("protein_id") or [""])[0]).strip()
                trans = str((qual.get("translation") or [""])[0]).strip()
                prod = str((qual.get("product") or [""])[0]).strip()
                if locus and trans:
                    records[locus] = (prod, _clean_aa_seq(trans))
    except Exception as exc:
        logger.warning("解析 GenBank 蛋白序列失败 (%s): %s", gbk_path, exc)
    return records


def _parse_anno_tsv_products(tsv_path: Path) -> Dict[str, str]:
    """读取 ANNO.tsv 中的 locus_tag -> product 映射。"""
    if not tsv_path.is_file():
        return {}
    out: Dict[str, str] = {}
    try:
        with tsv_path.open("r", encoding="utf-8", errors="replace") as fh:
            reader = csv.reader(fh, delimiter="\t")
            header: Optional[List[str]] = None
            id_idx = 0
            prod_idx = 10
            for row in reader:
                if not row:
                    continue
                if header is None and any(col.lower() in {"locus_tag", "product", "cds_id", "id"} for col in row):
                    header = [c.strip().lower() for c in row]
                    for cand in ("locus_tag", "cds_id", "id"):
                        if cand in header:
                            id_idx = header.index(cand)
                            break
                    for cand in ("product", "description", "function"):
                        if cand in header:
                            prod_idx = header.index(cand)
                            break
                    continue
                if len(row) > max(id_idx, prod_idx):
                    cid = row[id_idx].strip()
                    prod = row[prod_idx].strip()
                    if cid and prod:
                        out[cid] = prod
    except OSError as exc:
        logger.warning("读取注释 TSV 失败 (%s): %s", tsv_path, exc)
    return out


def _classify_rbp_from_text(product: str) -> Tuple[Optional[str], float]:
    text = str(product or "").strip()
    if not text or _EXCLUDE_NON_RBP_RE.search(text):
        return None, 0.0
    if _PRIMARY_RBP_RE.search(text):
        return "TAIL_FIBER_RBP", 1.0
    if _SECONDARY_RBP_RE.search(text):
        return "TAIL_ACCESSORY_RBP", 0.70
    return None, 0.0


def _resolve_existing_path(raw_path: Any) -> Optional[Path]:
    text = str(raw_path or "").strip()
    if not text:
        return None
    p = Path(text)
    return p if p.is_file() else None


def _extract_rbps_from_structure(
    ps_row: Mapping[str, Any],
    seq_lookup: Mapping[str, Tuple[str, str]],
) -> List[Dict[str, Any]]:
    """优先从 phage_structure 的 structure_report.json 中抽取高置信度 RBP/尾丝蛋白。"""
    files = _safe_json_loads(ps_row.get("files_json"))
    report_path = _resolve_existing_path(ps_row.get("result_path")) or _resolve_existing_path(files.get("json"))
    if report_path is None:
        return []

    local_seqs = dict(seq_lookup)
    if not local_seqs:
        gbk_p = _resolve_existing_path(files.get("gbk"))
        if gbk_p:
            local_seqs.update(_parse_gbk_proteins(gbk_p))

    try:
        report = json.loads(report_path.read_text(encoding="utf-8", errors="replace"))
    except Exception as exc:
        logger.warning("读取噬菌体结构报告失败 (%s): %s", report_path, exc)
        return []

    picked: List[Dict[str, Any]] = []
    seen_ids: set[str] = set()
    for contig in report.get("contigs") or []:
        for prot in contig.get("structural_proteins") or []:
            locus = str(prot.get("locus_tag") or "").strip()
            if not locus or locus in seen_ids:
                continue
            role = str(prot.get("structural_role") or "").strip()
            product = str(prot.get("product") or prot.get("raw_product") or "").strip()
            ptf_prob = float(prot.get("ptf_tail_prob") or 0.0)

            weight = _STRUCTURE_RBP_WEIGHTS.get(role, 0.0)
            if weight <= 0.0 and ptf_prob >= 0.75 and not _EXCLUDE_NON_RBP_RE.search(product):
                role_txt, w_txt = _classify_rbp_from_text(product)
                if role_txt:
                    role = role_txt
                    weight = w_txt
            if weight <= 0.0:
                continue

            desc_faa, seq_aa = local_seqs.get(locus, ("", ""))
            if len(seq_aa) < MIN_RBP_AA_LENGTH:
                continue
            seen_ids.add(locus)
            picked.append(
                {
                    "locus_tag": locus,
                    "product": product or desc_faa or role,
                    "role": role,
                    "role_weight": weight,
                    "length_aa": len(seq_aa),
                    "seq_sha256": hashlib.sha256(seq_aa.encode("utf-8")).hexdigest()[:16],
                    "seq_aa": seq_aa,
                    "source": "phage_structure",
                }
            )
    picked.sort(key=lambda x: (-float(x["role_weight"]), -int(x["length_aa"]), str(x["locus_tag"])))
    return picked[:12]


def _extract_rbps_from_annotation(
    anno_row: Mapping[str, Any],
    seq_lookup: Mapping[str, Tuple[str, str]],
) -> List[Dict[str, Any]]:
    """
    当无结构分析产物时，从注释产物提取候选 RBP 蛋白。

    优先融合 `features.json` 中经过统一门控的 `is_rbp` 标记（含 PhaRBP 专库同源命中），
    再补充 `ANNO.tsv` 文本关键词提取，并按 locus_tag 去重。
    """
    if not seq_lookup:
        return []
    from src.core.bio_services.rbp_classifier import classify_rbp_candidate

    files = _safe_json_loads(anno_row.get("files_json"))
    tsv_p = _resolve_existing_path(files.get("tsv"))
    tsv_products = _parse_anno_tsv_products(tsv_p) if tsv_p else {}

    picked_map: Dict[str, Dict[str, Any]] = {}

    # 1. 优先吸收 features.json 中已通过精修门控的 is_rbp 蛋白（含 PhaRBP 发现的泛称 tail protein）
    features_p = _resolve_existing_path(files.get("features_json"))
    if features_p is not None:
        try:
            raw_feats = json.loads(features_p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            raw_feats = []
        if isinstance(raw_feats, list):
            for feat in raw_feats:
                if not isinstance(feat, dict) or feat.get("feature_type", "CDS") != "CDS":
                    continue
                locus = str(feat.get("locus_tag") or feat.get("id") or "").strip()
                if not locus:
                    continue
                seq_aa = str(feat.get("translation") or "").strip()
                if not seq_aa and locus in seq_lookup:
                    seq_aa = seq_lookup[locus][1]
                if len(seq_aa) < MIN_RBP_AA_LENGTH:
                    continue
                product = str(feat.get("product") or tsv_products.get(locus) or "").strip()
                rbp_info = feat.get("rbp_info") if isinstance(feat.get("rbp_info"), dict) else None
                pharbp_hit = rbp_info if (rbp_info and (rbp_info.get("target_id") or rbp_info.get("asset_id"))) else None
                cls_res = classify_rbp_candidate(product, length_aa=len(seq_aa), pharbp_hit=pharbp_hit)
                if not cls_res.is_rbp and not (feat.get("is_rbp") and not cls_res.reason.startswith("命中非 RBP")):
                    continue
                is_pharbp = bool(pharbp_hit) or cls_res.evidence_source in ("pharbp_homology", "pharbp_plus_text")
                picked_map[locus] = {
                    "locus_tag": locus,
                    "product": product or "Putative receptor-binding protein",
                    "role": cls_res.role or "RBP",
                    "role_weight": max(0.85, float(cls_res.role_weight or 0.85)),
                    "length_aa": len(seq_aa),
                    "seq_sha256": hashlib.sha256(seq_aa.encode("utf-8")).hexdigest()[:16],
                    "seq_aa": seq_aa,
                    "source": "annotation_pharbp" if is_pharbp else "annotation",
                }

    # 2. 补充从 ANNO.tsv / ANNO.faa 文本关键词提取（兼容历史无 features.json 记录）
    for locus, (header_desc, seq_aa) in seq_lookup.items():
        if locus in picked_map or len(seq_aa) < MIN_RBP_AA_LENGTH:
            continue
        product = tsv_products.get(locus) or header_desc
        cls_res = classify_rbp_candidate(product, length_aa=len(seq_aa), pharbp_hit=None)
        if cls_res.is_rbp:
            role, weight = cls_res.role, cls_res.role_weight
        else:
            role, weight = _classify_rbp_from_text(product)
        if not role or weight <= 0.0:
            continue
        picked_map[locus] = {
            "locus_tag": locus,
            "product": product,
            "role": role,
            "role_weight": weight,
            "length_aa": len(seq_aa),
            "seq_sha256": hashlib.sha256(seq_aa.encode("utf-8")).hexdigest()[:16],
            "seq_aa": seq_aa,
            "source": "annotation",
        }

    picked = list(picked_map.values())
    picked.sort(key=lambda x: (-float(x["role_weight"]), -int(x["length_aa"]), str(x["locus_tag"])))
    return picked[:12]


def _extract_defense_and_lifestyle(anno_row: Optional[Mapping[str, Any]]) -> Tuple[str, str, List[Dict[str, Any]], List[Dict[str, Any]]]:
    """从 annotation_tasks 的 summary_json 与 safety_audit_json 提取生活史、宿主防御与噬菌体抗防御特征。"""
    if not anno_row:
        return "", "unavailable", [], []

    summary = _safe_json_loads(anno_row.get("summary_json"))
    safety = _safe_json_loads(anno_row.get("safety_audit_json"))
    la = safety.get("lifestyle_assessment")
    lifestyle = str(summary.get("lifestyle") or (la.get("lifestyle") if isinstance(la, dict) else "") or "").strip()
    scan_status = str(safety.get("defense_scan_status") or "unavailable").strip().lower()

    host_defenses: List[Dict[str, Any]] = []
    seen_def: set[Tuple[str, str, str]] = set()
    for hit in safety.get("host_defense_hits") or []:
        if not isinstance(hit, dict):
            continue
        raw_name = str(hit.get("hmm_name") or hit.get("name") or "").strip()
        if not raw_name:
            continue
        norm = normalize_defense_family(raw_name)
        cds_id = str(hit.get("cds_id") or "")
        key = (cds_id, norm["family"], norm["raw_name"])
        if key in seen_def:
            continue
        seen_def.add(key)
        host_defenses.append(
            {
                "cds_id": cds_id,
                "family": norm["family"],
                "subtype": norm["subtype"],
                "raw_name": norm["raw_name"],
                "bitscore": hit.get("bitscore"),
            }
        )

    anti_defenses: List[Dict[str, Any]] = []
    seen_anti: set[Tuple[str, str]] = set()
    for hit in safety.get("anti_defense_systems") or []:
        if not isinstance(hit, dict):
            continue
        raw_name = str(hit.get("hmm_name") or hit.get("name") or "").strip()
        if not raw_name:
            continue
        norm = normalize_anti_defense_factor(raw_name)
        key = (norm["target_family"], norm["raw_name"])
        if key in seen_anti:
            continue
        seen_anti.add(key)
        anti_defenses.append(
            {
                "cds_id": str(hit.get("cds_id") or ""),
                "label": norm["label"],
                "target_family": norm["target_family"],
                "subtype": norm["subtype"],
                "raw_name": norm["raw_name"],
                "source": str(hit.get("library") or "defense_scanner"),
            }
        )

    for acr in safety.get("anti_crispr_genes") or []:
        if not isinstance(acr, dict):
            continue
        src = str(acr.get("source") or "").lower()
        ident = float(acr.get("identity") or 0.0)
        # 过滤低置信 Acranker 预测，保留 >=80% 或高置信数据库直命中
        if "acranker" in src and ident < 80.0:
            continue
        raw_name = str(acr.get("target_id") or "Anti-CRISPR").strip()
        norm = normalize_anti_defense_factor(raw_name if "acr" in raw_name.lower() else f"Anti-CRISPR:{raw_name}")
        key = (norm["target_family"], norm["raw_name"])
        if key in seen_anti:
            continue
        seen_anti.add(key)
        anti_defenses.append(
            {
                "cds_id": str(acr.get("cds_id") or ""),
                "label": "Anti-CRISPR",
                "target_family": "CRISPR-Cas",
                "subtype": norm["subtype"],
                "raw_name": raw_name,
                "source": str(acr.get("source") or "phagescope"),
            }
        )

    if host_defenses and scan_status == "unavailable":
        scan_status = "completed"
    return lifestyle, scan_status, host_defenses, anti_defenses


class GenomicFeatureService:
    """样本 RBP 尾丝蛋白与防御/抗防御特征增量提取与持久化查询服务。"""

    def __init__(
        self,
        bridge: Optional[BiobankGenomicBridge] = None,
        *,
        strain_db_path: Optional[str | Path] = None,
        annotation_db_path: Optional[str | Path] = None,
        phage_structure_db_path: Optional[str | Path] = None,
    ) -> None:
        if bridge is not None:
            self.bridge = bridge
        else:
            self.bridge = BiobankGenomicBridge(
                strain_db_path=strain_db_path,
                annotation_db_path=annotation_db_path,
                phage_structure_db_path=phage_structure_db_path,
            )
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        if not self.bridge.strain_db_path.is_file():
            return
        with closing(sqlite3.connect(self.bridge.strain_db_path)) as conn:
            ensure_biobank_schema(conn.cursor())
            conn.commit()

    def _load_task_row(self, module: str, task_id: str) -> Optional[Dict[str, Any]]:
        if module == "annotation":
            rows = self.bridge._query_existing_db(
                self.bridge.annotation_db_path,
                "annotation_tasks",
                "SELECT * FROM annotation_tasks WHERE task_id = ?",
                [task_id],
            )
            return dict(rows[0]) if rows else None
        if module == "phage_structure":
            rows = self.bridge._query_existing_db(
                self.bridge.phage_structure_db_path,
                "phage_structure_tasks",
                "SELECT * FROM phage_structure_tasks WHERE task_id = ?",
                [task_id],
            )
            return dict(rows[0]) if rows else None
        return None

    @staticmethod
    def _build_signature(
        anno_row: Optional[Mapping[str, Any]],
        ps_row: Optional[Mapping[str, Any]],
    ) -> str:
        parts = [
            f"a:{anno_row.get('task_id')}:{anno_row.get('updated_at')}" if anno_row else "a:none",
            f"s:{ps_row.get('task_id')}:{ps_row.get('updated_at')}" if ps_row else "s:none",
        ]
        return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:24]

    @staticmethod
    def _extract_feature_payload(
        *,
        sample_id: str,
        sample_type: str,
        anno_row: Optional[Mapping[str, Any]],
        ps_row: Optional[Mapping[str, Any]],
    ) -> Dict[str, Any]:
        seq_lookup: Dict[str, Tuple[str, str]] = {}
        if anno_row:
            files = _safe_json_loads(anno_row.get("files_json"))
            faa_p = _resolve_existing_path(files.get("faa"))
            if faa_p:
                seq_lookup = _parse_faa_file(faa_p)
            else:
                gbk_p = _resolve_existing_path(files.get("gbk"))
                if gbk_p:
                    seq_lookup = _parse_gbk_proteins(gbk_p)

        rbps: List[Dict[str, Any]] = []
        is_phage = sample_type.lower() == "phage" or (
            anno_row is not None and str(anno_row.get("sample_type") or "").upper() == "PHAGE"
        ) or ps_row is not None
        if is_phage:
            if ps_row:
                rbps = _extract_rbps_from_structure(ps_row, seq_lookup)
            if not rbps and anno_row:
                rbps = _extract_rbps_from_annotation(anno_row, seq_lookup)

        lifestyle, scan_status, host_defenses, anti_defenses = _extract_defense_and_lifestyle(anno_row)
        sig = GenomicFeatureService._build_signature(anno_row, ps_row)

        return {
            "sample_id": sample_id,
            "sample_type": sample_type or ("Phage" if is_phage else "Bacteria"),
            "source_signature": sig,
            "annotation_task_id": str(anno_row["task_id"]) if anno_row else None,
            "structure_task_id": str(ps_row["task_id"]) if ps_row else None,
            "lifestyle": lifestyle,
            "defense_scan_status": scan_status,
            "rbp_proteins": rbps,
            "defense_systems": host_defenses,
            "anti_defense_factors": anti_defenses,
        }

    def sync_all_linked_features(self, *, force_refresh: bool = False) -> Dict[str, Any]:
        """增量提取并缓存全部已关联样本的 RBP 尾丝蛋白与防御/抗防御特征。"""
        if not self.bridge.strain_db_path.is_file():
            return {"extracted_count": 0, "reused_cached": 0, "phages_with_rbp": 0, "hosts_with_defense": 0}

        link_rows = self.bridge._query_existing_db(
            self.bridge.strain_db_path,
            "sample_analysis_links",
            """
            SELECT sample_id, module, task_id, updated_at, created_at
            FROM sample_analysis_links
            WHERE module IN ('annotation', 'phage_structure')
            ORDER BY updated_at DESC, created_at DESC
            """,
            [],
        )
        links_by_sample: Dict[str, Dict[str, str]] = {}
        for row in link_rows:
            sid = str(row["sample_id"])
            mod = str(row["module"])
            mod_map = links_by_sample.setdefault(sid, {})
            if mod not in mod_map:
                mod_map[mod] = str(row["task_id"])

        if not links_by_sample:
            return {"extracted_count": 0, "reused_cached": 0, "phages_with_rbp": 0, "hosts_with_defense": 0}

        records_map = self.bridge._fetch_records_map(list(links_by_sample.keys()))
        cached_sigs = self._load_cached_signatures()

        extracted = 0
        reused = 0
        now_iso = datetime.now(timezone.utc).isoformat()
        to_upsert: List[Dict[str, Any]] = []

        for sid, mod_map in links_by_sample.items():
            anno_row = self._load_task_row("annotation", mod_map["annotation"]) if "annotation" in mod_map else None
            ps_row = self._load_task_row("phage_structure", mod_map["phage_structure"]) if "phage_structure" in mod_map else None
            if not anno_row and not ps_row:
                continue
            sig = self._build_signature(anno_row, ps_row)
            if not force_refresh and cached_sigs.get(sid) == sig:
                reused += 1
                continue
            rec = records_map.get(sid, {})
            feat = self._extract_feature_payload(
                sample_id=sid,
                sample_type=str(rec.get("sample_type") or ""),
                anno_row=anno_row,
                ps_row=ps_row,
            )
            to_upsert.append(feat)
            extracted += 1

        if to_upsert:
            with closing(sqlite3.connect(self.bridge.strain_db_path)) as conn:
                for feat in to_upsert:
                    conn.execute(
                        """
                        INSERT INTO biobank_sample_genomic_features (
                            sample_id, sample_type, source_signature, annotation_task_id, structure_task_id,
                            lifestyle, defense_scan_status, rbp_proteins_json, defense_systems_json,
                            anti_defense_json, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(sample_id) DO UPDATE SET
                            sample_type = excluded.sample_type,
                            source_signature = excluded.source_signature,
                            annotation_task_id = excluded.annotation_task_id,
                            structure_task_id = excluded.structure_task_id,
                            lifestyle = excluded.lifestyle,
                            defense_scan_status = excluded.defense_scan_status,
                            rbp_proteins_json = excluded.rbp_proteins_json,
                            defense_systems_json = excluded.defense_systems_json,
                            anti_defense_json = excluded.anti_defense_json,
                            updated_at = excluded.updated_at
                        """,
                        (
                            feat["sample_id"],
                            feat["sample_type"],
                            feat["source_signature"],
                            feat["annotation_task_id"],
                            feat["structure_task_id"],
                            feat["lifestyle"],
                            feat["defense_scan_status"],
                            json.dumps(feat["rbp_proteins"], ensure_ascii=False),
                            json.dumps(feat["defense_systems"], ensure_ascii=False),
                            json.dumps(feat["anti_defense_factors"], ensure_ascii=False),
                            now_iso,
                        ),
                    )
                conn.commit()

        all_cached = self.get_all_cached_features()
        phages_with_rbp = sum(1 for f in all_cached.values() if f["rbp_proteins"])
        hosts_with_defense = sum(
            1 for f in all_cached.values() if f["defense_systems"] or f["defense_scan_status"] == "completed" and f["sample_type"].lower() != "phage"
        )
        return {
            "extracted_count": extracted,
            "reused_cached": reused,
            "total_cached_samples": len(all_cached),
            "phages_with_rbp": phages_with_rbp,
            "hosts_with_defense": hosts_with_defense,
        }

    def _load_cached_signatures(self) -> Dict[str, str]:
        rows = self.bridge._query_existing_db(
            self.bridge.strain_db_path,
            "biobank_sample_genomic_features",
            "SELECT sample_id, source_signature FROM biobank_sample_genomic_features",
            [],
        )
        return {str(r["sample_id"]): str(r["source_signature"] or "") for r in rows}

    @staticmethod
    def _hydrate_row(row: sqlite3.Row) -> Dict[str, Any]:
        def _loads_list(raw: Any) -> List[Dict[str, Any]]:
            try:
                parsed = json.loads(raw or "[]")
                return parsed if isinstance(parsed, list) else []
            except Exception:
                return []

        return {
            "sample_id": str(row["sample_id"]),
            "sample_type": str(row["sample_type"] or ""),
            "source_signature": str(row["source_signature"] or ""),
            "annotation_task_id": row["annotation_task_id"],
            "structure_task_id": row["structure_task_id"],
            "lifestyle": str(row["lifestyle"] or ""),
            "defense_scan_status": str(row["defense_scan_status"] or "unavailable"),
            "rbp_proteins": _loads_list(row["rbp_proteins_json"]),
            "defense_systems": _loads_list(row["defense_systems_json"]),
            "anti_defense_factors": _loads_list(row["anti_defense_json"]),
            "updated_at": row["updated_at"],
        }

    def get_sample_feature(self, sample_id: str) -> Optional[Dict[str, Any]]:
        rows = self.bridge._query_existing_db(
            self.bridge.strain_db_path,
            "biobank_sample_genomic_features",
            "SELECT * FROM biobank_sample_genomic_features WHERE sample_id = ?",
            [sample_id],
        )
        return self._hydrate_row(rows[0]) if rows else None

    def get_all_cached_features(self) -> Dict[str, Dict[str, Any]]:
        rows = self.bridge._query_existing_db(
            self.bridge.strain_db_path,
            "biobank_sample_genomic_features",
            "SELECT * FROM biobank_sample_genomic_features",
            [],
        )
        return {str(r["sample_id"]): self._hydrate_row(r) for r in rows}

    def refresh_sample_feature(self, sample_id: str) -> Optional[Dict[str, Any]]:
        """关联新增或解绑后，单样本增量刷新 RBP/防御特征缓存并清理失效同源比对行。"""
        clean_sid = str(sample_id or "").strip()
        if not clean_sid or not self.bridge.strain_db_path.is_file():
            return None

        link_rows = self.bridge._query_existing_db(
            self.bridge.strain_db_path,
            "sample_analysis_links",
            """
            SELECT module, task_id
            FROM sample_analysis_links
            WHERE sample_id = ? AND module IN ('annotation', 'phage_structure')
            ORDER BY updated_at DESC, created_at DESC
            """,
            [clean_sid],
        )
        mod_map: Dict[str, str] = {}
        for row in link_rows:
            mod = str(row["module"])
            if mod not in mod_map:
                mod_map[mod] = str(row["task_id"])

        anno_row = self._load_task_row("annotation", mod_map["annotation"]) if "annotation" in mod_map else None
        ps_row = self._load_task_row("phage_structure", mod_map["phage_structure"]) if "phage_structure" in mod_map else None

        if not anno_row and not ps_row:
            with closing(sqlite3.connect(self.bridge.strain_db_path)) as conn:
                conn.execute("DELETE FROM biobank_sample_genomic_features WHERE sample_id = ?", (clean_sid,))
                conn.execute(
                    "DELETE FROM biobank_rbp_homology_cache WHERE phage_a_id = ? OR phage_b_id = ?",
                    (clean_sid, clean_sid),
                )
                conn.commit()
            return None

        records_map = self.bridge._fetch_records_map([clean_sid])
        rec = records_map.get(clean_sid, {})
        feat = self._extract_feature_payload(
            sample_id=clean_sid,
            sample_type=str(rec.get("sample_type") or ""),
            anno_row=anno_row,
            ps_row=ps_row,
        )
        now_iso = datetime.now(timezone.utc).isoformat()
        with closing(sqlite3.connect(self.bridge.strain_db_path)) as conn:
            old_row = conn.execute(
                "SELECT source_signature FROM biobank_sample_genomic_features WHERE sample_id = ?",
                (clean_sid,),
            ).fetchone()
            old_sig = str(old_row[0] or "") if old_row else ""
            conn.execute(
                """
                INSERT INTO biobank_sample_genomic_features (
                    sample_id, sample_type, source_signature, annotation_task_id, structure_task_id,
                    lifestyle, defense_scan_status, rbp_proteins_json, defense_systems_json,
                    anti_defense_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(sample_id) DO UPDATE SET
                    sample_type = excluded.sample_type,
                    source_signature = excluded.source_signature,
                    annotation_task_id = excluded.annotation_task_id,
                    structure_task_id = excluded.structure_task_id,
                    lifestyle = excluded.lifestyle,
                    defense_scan_status = excluded.defense_scan_status,
                    rbp_proteins_json = excluded.rbp_proteins_json,
                    defense_systems_json = excluded.defense_systems_json,
                    anti_defense_json = excluded.anti_defense_json,
                    updated_at = excluded.updated_at
                """,
                (
                    feat["sample_id"],
                    feat["sample_type"],
                    feat["source_signature"],
                    feat["annotation_task_id"],
                    feat["structure_task_id"],
                    feat["lifestyle"],
                    feat["defense_scan_status"],
                    json.dumps(feat["rbp_proteins"], ensure_ascii=False),
                    json.dumps(feat["defense_systems"], ensure_ascii=False),
                    json.dumps(feat["anti_defense_factors"], ensure_ascii=False),
                    now_iso,
                ),
            )
            if old_sig != feat["source_signature"]:
                conn.execute(
                    "DELETE FROM biobank_rbp_homology_cache WHERE phage_a_id = ? OR phage_b_id = ?",
                    (clean_sid, clean_sid),
                )
            conn.commit()

        defense_families = sorted(
            {str(d.get("family") or "").strip() for d in feat["defense_systems"] if d.get("family")}
        )
        anti_defense_families = sorted(
            {
                str(a.get("label") or a.get("target_family") or "").strip()
                for a in feat["anti_defense_factors"]
                if a.get("label") or a.get("target_family")
            }
        )
        return {
            **feat,
            "rbp_count": len(feat["rbp_proteins"]),
            "defense_families": defense_families,
            "anti_defense_families": anti_defense_families,
        }

    def extract_standalone_task_feature(
        self,
        *,
        task_id: str,
        task_module: str = "annotation",
    ) -> Dict[str, Any]:
        """直接从任意已完成的注释或噬菌体结构任务提取 RBP 与抗防御特征（无需先建档入库）。"""
        clean_mod = (task_module or "annotation").strip().lower()
        if clean_mod not in {"annotation", "phage_structure"}:
            raise ValueError(f"不支持的任务模块: {task_module}")

        anno_row = self._load_task_row("annotation", task_id) if clean_mod == "annotation" else None
        ps_row = self._load_task_row("phage_structure", task_id) if clean_mod == "phage_structure" else None
        if not anno_row and not ps_row:
            raise LookupError(f"未找到已完成任务: {clean_mod}/{task_id}")

        tname = str((anno_row or ps_row or {}).get("task_name") or task_id)
        feat = self._extract_feature_payload(
            sample_id=f"task:{clean_mod}:{task_id}",
            sample_type="Phage",
            anno_row=anno_row,
            ps_row=ps_row,
        )
        feat["task_name"] = tname
        return feat
