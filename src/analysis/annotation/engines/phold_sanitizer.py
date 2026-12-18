# -*- coding: utf-8 -*-
"""
Phold 专用 GenBank 清洗与假定蛋白过滤工具 (phold_sanitizer)

解决三类导致 Phold 1.2.4 解析退出的真实问题：
1. LOCUS / DEFINITION / ACCESSION / VERSION 含冒号 `:` 或管道符 `|`（如前噬菌体导出 ID `Phage_001|contig_4:1-61575`）；
2. 长 Contig ID 截断至 16 字符后引发多区段重名冲突；
3. CDS 含 `phrog` 但缺失 `ID` 导致 Phold 样式识别触发 `ERROR -> sys.exit(1)`；
4. 仅将尚未注释的假定蛋白送入 Phold 3D 折叠，避免对已知蛋白重复做 ProstT5 GPU 推理。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Sequence, Set, Tuple

from Bio import SeqIO
from Bio.Seq import Seq
from Bio.SeqFeature import ExactPosition, FeatureLocation, SeqFeature
from Bio.SeqRecord import SeqRecord

from ..fuser import AnnotationFuser
from ..types import FeatureItem

_UNSAFE_ID_CHARS_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _sanitize_ascii_token(raw: str, fallback: str, max_len: int = 44) -> str:
    cleaned = _UNSAFE_ID_CHARS_RE.sub("_", str(raw or "").strip()).strip("_")
    if not cleaned:
        cleaned = fallback
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip("_") or fallback
    return cleaned


def _resolve_original_contig_id(record: SeqRecord, known_contigs: Sequence[str]) -> str:
    """从 GenBank 的 description/id 恢复未截断的原始 contig_id。"""
    known_set = set(known_contigs)
    rec_id = str(record.id or "").strip()
    if rec_id in known_set:
        return rec_id

    desc = str(record.description or "").strip()
    if desc:
        first_token = desc.split()[0].strip()
        if first_token in known_set:
            return first_token
        if first_token:
            for k in known_contigs:
                if k == first_token or k.startswith(first_token):
                    return k

    if rec_id:
        for k in known_contigs:
            if k.startswith(rec_id):
                return k
    return rec_id or "Contig_1"


def _build_unannotated_lookup(
    features: Sequence[FeatureItem],
) -> Tuple[Set[str], Set[Tuple[str, int, int, str]]]:
    """收集仍待 Phold 补漏的假定蛋白 locus_tag 与坐标索引。"""
    locus_tags: Set[str] = set()
    coord_keys: Set[Tuple[str, int, int, str]] = set()
    for feat in features:
        if feat.feature_type != "CDS":
            continue
        if not AnnotationFuser.is_unannotated(feat.product):
            continue
        if feat.locus_tag:
            locus_tags.add(feat.locus_tag)
        coord_keys.add((feat.contig_id or "", int(feat.start), int(feat.end), str(feat.strand or "+")))
    return locus_tags, coord_keys


def prepare_phold_input_gbk(
    input_gbk: Path,
    features: Sequence[FeatureItem],
    out_gbk: Path,
    *,
    only_unannotated: bool = True,
) -> Tuple[int, Dict[str, str]]:
    """
    从中间 GenBank 生成 Phold 1.2.4 绝对兼容的清洗版临时 GenBank。

    返回:
        (保留送入 Phold 的 CDS 数量, {safe_contig_id: original_contig_id})
    """
    src_path = Path(input_gbk)
    if not src_path.is_file() or src_path.stat().st_size == 0:
        return 0, {}

    known_contigs = list(dict.fromkeys(f.contig_id for f in features if f.contig_id))
    unanno_loci, unanno_coords = _build_unannotated_lookup(features)

    clean_records: List[SeqRecord] = []
    safe_to_orig: Dict[str, str] = {}
    used_protein_ids: Set[str] = set()
    kept_cds_count = 0
    cds_seq_idx = 0

    for idx, record in enumerate(SeqIO.parse(str(src_path), "genbank"), start=1):
        safe_id = f"C{idx:04d}"
        orig_contig_id = _resolve_original_contig_id(record, known_contigs)
        seq_str = str(record.seq or "")
        if not seq_str:
            continue

        clean_rec = SeqRecord(
            Seq(seq_str),
            id=safe_id,
            name=safe_id,
            description=f"{safe_id} phage genome",
            annotations={"molecule_type": "DNA", "data_file_division": "PHG"},
        )
        clean_rec.features.append(
            SeqFeature(
                FeatureLocation(ExactPosition(0), ExactPosition(len(seq_str))),
                type="source",
                qualifiers={"organism": "Bacteriophage", "mol_type": "genomic DNA"},
            )
        )

        rec_cds_kept = 0
        for feat in record.features:
            if feat.type != "CDS":
                continue
            q = feat.qualifiers or {}
            translation = str((q.get("translation") or [""])[0]).strip().replace("*", "")
            if len(translation) < 10:
                continue

            locus_tag = str((q.get("locus_tag") or [""])[0]).strip()
            product = str((q.get("product") or ["hypothetical protein"])[0]).strip()
            start_1 = int(feat.location.start) + 1
            end_1 = int(feat.location.end)
            strand_str = "-" if (feat.location.strand or 1) < 0 else "+"

            if only_unannotated:
                is_target = (
                    (locus_tag and locus_tag in unanno_loci)
                    or (orig_contig_id, start_1, end_1, strand_str) in unanno_coords
                    or (not unanno_loci and not unanno_coords and AnnotationFuser.is_unannotated(product))
                )
                if not is_target:
                    continue

            cds_seq_idx += 1
            raw_pid = str((q.get("protein_id") or [locus_tag or f"{safe_id}_CDS_{cds_seq_idx:04d}"])[0])
            safe_pid = _sanitize_ascii_token(raw_pid, f"{safe_id}_P{cds_seq_idx:04d}", max_len=44)
            if safe_pid in used_protein_ids:
                safe_pid = f"{safe_id}_P{cds_seq_idx:04d}"
            used_protein_ids.add(safe_pid)

            safe_lt = _sanitize_ascii_token(locus_tag or safe_pid, f"{safe_id}_L{cds_seq_idx:04d}", max_len=44)
            strand_val = -1 if strand_str == "-" else 1

            # 统一输出干净的 NCBI RefSeq 风格 qualifiers（无 phrog、必含 protein_id），
            # 确保 Phold 1.2.4 稳定走 method="NCBI" 通道且不受冒号/长 ID 干扰。
            clean_rec.features.append(
                SeqFeature(
                    FeatureLocation(ExactPosition(start_1 - 1), ExactPosition(end_1), strand=strand_val),
                    type="CDS",
                    qualifiers={
                        "locus_tag": [safe_lt],
                        "protein_id": [safe_pid],
                        "product": ["hypothetical protein"],
                        "translation": [translation],
                    },
                )
            )
            rec_cds_kept += 1
            kept_cds_count += 1

        if rec_cds_kept > 0:
            clean_records.append(clean_rec)
            safe_to_orig[safe_id] = orig_contig_id

    if not clean_records or kept_cds_count == 0:
        return 0, {}

    out_path = Path(out_gbk)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    SeqIO.write(clean_records, str(out_path), "genbank")
    return kept_cds_count, safe_to_orig
